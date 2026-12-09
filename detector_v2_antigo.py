"""
Detector de eventos do Smart Bottle (versão online das regras da Entrega V2).

Recebe as leituras da ESP32 uma a uma (4 por segundo) e devolve um evento
quando a garrafa volta para a base e o peso estabiliza:

    peso aumentou            -> reabastecimento   (não soma)
    saiu menos de 5 g        -> levantou          (não soma)
    saiu >= 5 g, ângulo de gole claro       -> gole      (SOMA)
    saiu >= 5 g, ângulo perto do limiar     -> incerto   (não soma)
    saiu >= 5 g, ângulo claramente acima    -> descarte  (não soma)

Reabastecimento feito com a garrafa parada na base também é detectado,
pelo aumento do nível estável.
"""
import math
import statistics as st

# ---------------- Calibração e limiares (ajuste aqui) ----------------
FATOR = -402.0           # contagens do HX711 por grama (negativo: célula invertida)
TARA_RAW = -309700       # leitura com a garrafa VAZIA na base (o app tem botão de tara)
LIMIAR_FORA_G = -150.0   # abaixo disso a garrafa saiu da base (no ar fica ~ -347 g)
MIN_SAIDA_G = 5.0        # saiu menos que isso = só levantou
LIMIAR_INCL = 101.5      # limiar gole x descarte do modelo da V2 (graus)
MARGEM_INCL = 2.0        # faixa de incerteza: 99,5° a 103,5° vira "incerto"
ESTAVEL_N = 4            # amostras seguidas (~1 s) para o peso ser considerado estável
ESTAVEL_FAIXA_G = 3.0    # variação máxima dentro dessas amostras
REABAST_MIN_G = 20.0     # aumento na base, sem levantar, que conta como reabastecimento
REABAST_ESTAVEL_N = 8    # ~2 s parado antes de fechar um reabastecimento
TIMEOUT_EVENTO_S = 60.0  # evento que não estabiliza é fechado mesmo assim
# ---------------------------------------------------------------------


class Detector:
    def __init__(self, tara_raw=TARA_RAW, fator=FATOR):
        self.tara_raw = tara_raw
        self.fator = fator
        self.estado = "BASE"     # BASE | FORA | VOLTANDO
        self.buf = []            # pesos recentes (g) com a garrafa na base
        self.raw_buf = []        # leituras brutas recentes na base (para a tara)
        self.ref = None          # vetor do acelerômetro com a garrafa em pé
        self.nivel = None        # último peso estável na base
        self.ev = None
        self.volta = []
        self.incl_atual = 0.0

    # ---------- utilidades ----------
    def gramas(self, raw):
        return (raw - self.tara_raw) / self.fator

    def _incl(self, a):
        r = self.ref
        na = math.sqrt(sum(x * x for x in a))
        nr = math.sqrt(sum(x * x for x in r))
        if na == 0 or nr == 0:
            return 0.0
        c = sum(x * y for x, y in zip(a, r)) / (na * nr)
        return math.degrees(math.acos(max(-1.0, min(1.0, c))))

    def peso_atual(self):
        """Peso de água na garrafa (g), ou None se ela não está na base."""
        if self.estado != "BASE" or not self.buf:
            return None
        return st.median(self.buf[-ESTAVEL_N:])

    def pode_tarar(self):
        ult = self.raw_buf[-REABAST_ESTAVEL_N:]
        return (self.estado == "BASE" and len(ult) == REABAST_ESTAVEL_N
                and (max(ult) - min(ult)) / abs(self.fator) <= ESTAVEL_FAIXA_G)

    def definir_tara(self):
        """Zera a balança com a leitura atual (garrafa vazia e parada na base)."""
        if not self.pode_tarar():
            return False
        self.tara_raw = st.median(self.raw_buf[-REABAST_ESTAVEL_N:])
        self.buf, self.nivel = [], None
        return True

    # ---------- entrada principal ----------
    def feed(self, s):
        """s: dict com t (segundos), peso_raw, ax, ay, az. Retorna evento (dict) ou None."""
        g = self.gramas(s["peso_raw"])
        a = (s["ax"], s["ay"], s["az"])
        if self.ref is None:
            self.ref = a
        incl = self._incl(a)
        self.incl_atual = incl

        if self.estado == "BASE":
            if g < LIMIAR_FORA_G:
                antes = self.buf[:-2] or self.buf      # ignora o transitório da subida
                self.ev = {"t_inicio": s["t"],
                           "peso_antes": st.median(antes[-12:]) if antes else 0.0,
                           "incl_max": incl, "t_incl60": 0.0, "t_ult": s["t"]}
                self.estado = "FORA"
                return None
            self.buf = (self.buf + [g])[-40:]
            self.raw_buf = (self.raw_buf + [s["peso_raw"]])[-40:]
            if incl < 20:   # adapta a referência "em pé" devagar
                self.ref = tuple(0.95 * r + 0.05 * x for r, x in zip(self.ref, a))
            return self._checa_base(s["t"])

        ev = self.ev
        dt = max(0.0, s["t"] - ev["t_ult"])     # max(): a ESP32 pode reiniciar o t_ms
        ev["t_ult"] = s["t"]
        ev["incl_max"] = max(ev["incl_max"], incl)
        if incl > 60:
            ev["t_incl60"] += dt

        if self.estado == "FORA":
            if g >= LIMIAR_FORA_G:
                self.estado, self.volta = "VOLTANDO", [g]
            return None

        # VOLTANDO: espera o peso estabilizar
        if g < LIMIAR_FORA_G:
            self.estado = "FORA"
            return None
        self.volta.append(g)
        self.raw_buf = (self.raw_buf + [s["peso_raw"]])[-40:]
        ult = self.volta[-ESTAVEL_N:]
        estavel = len(ult) == ESTAVEL_N and max(ult) - min(ult) <= ESTAVEL_FAIXA_G
        if estavel or s["t"] - ev["t_inicio"] > TIMEOUT_EVENTO_S:
            depois = st.median(ult)
            self.buf = list(ult)
            self.nivel = depois
            self.estado = "BASE"
            return self._classifica(ev, depois)
        return None

    def _checa_base(self, t):
        ult = self.buf[-REABAST_ESTAVEL_N:]
        if len(ult) < REABAST_ESTAVEL_N or max(ult) - min(ult) > ESTAVEL_FAIXA_G:
            return None
        nivel = st.median(ult)
        if self.nivel is None:
            self.nivel = nivel
            return None
        delta = nivel - self.nivel
        if delta >= REABAST_MIN_G:
            antes, self.nivel = self.nivel, nivel
            return {"tipo": "reabastecimento", "saiu_g": round(-delta, 1),
                    "peso_antes": round(antes, 1), "peso_depois": round(nivel, 1),
                    "incl_max": 0.0, "t_incl60": 0.0, "contado": False}
        if delta <= -REABAST_MIN_G:
            self.nivel = nivel
        return None

    def _classifica(self, ev, depois):
        saiu = ev["peso_antes"] - depois
        incl = ev["incl_max"]
        if saiu <= -MIN_SAIDA_G:
            tipo = "reabastecimento"
        elif saiu < MIN_SAIDA_G:
            tipo = "levantou"
        elif incl < LIMIAR_INCL - MARGEM_INCL:
            tipo = "gole"
        elif incl > LIMIAR_INCL + MARGEM_INCL:
            tipo = "descarte"
        else:
            tipo = "incerto"
        return {"tipo": tipo, "saiu_g": round(saiu, 1),
                "peso_antes": round(ev["peso_antes"], 1), "peso_depois": round(depois, 1),
                "incl_max": round(incl, 1), "t_incl60": round(ev["t_incl60"], 1),
                "contado": tipo == "gole"}
