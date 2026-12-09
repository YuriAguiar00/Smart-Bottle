"""
Detector de eventos do Smart Bottle - versão 3 (protótipo novo, sensores na base).

Recebe as leituras uma a uma (~43 por segundo com o firmware 50 Hz; também funciona
com o firmware antigo de 4 Hz, com menos precisão no tempo de inclinação) e devolve um
evento quando a garrafa volta parada para a base.

Diferença em relação à V2: agora a garrafa sai da base JUNTO com a base, então o peso
não cai para ~ -347 g ao levantar. O evento começa quando a inclinação passa de 20°
ou o peso se afasta do nível estável, e termina quando a garrafa fica em pé, parada
e com o peso estável por ~1 s.

Regra (validada em 21/11/2026, sem usar a direção da inclinação):

    1. peso subiu >= 20 g                          -> reabastecimento (não soma)
    2. saiu < 5 g  ou  inclinação máx. < 45°       -> levantou        (não soma)
    3. IMU zerada por > 1,5 s durante o evento     -> incerto         (app pergunta)
    4. saiu < 70% da água que havia                -> gole            (SOMA)
    5. saiu >= 70% e > 250 g                       -> descarte        (não soma)
    6. saiu >= 70% e <= 250 g  (zona difícil: beber tudo x descartar pouco)
         tempo de 30° a 80° < 0,70 s -> descarte; > 0,80 s (ou não chegou a 80°) -> gole;
         entre os dois -> incerto. O evento sai marcado com "zona": a página pede para
         conferir e tem botão para trocar gole <-> descarte.
         Com PERGUNTAR_NA_ZONA = True, toda a zona vira incerto e o tempo vira sugestão.

Validação (coleta de 21/11, dados novos): fora da zona difícil, nenhum erro;
na zona, 3 erros em 17 eventos limpos. Por isso o botão de corrigir.

Tempo de 30° a 80° INTERPOLADO (29/11/2026): o instante em que a inclinação cruza 30° e 80°
é estimado por interpolação linear entre a leitura de antes e a de depois do cruzamento, em vez
de usar o instante da primeira leitura acima do limiar. A 4 Hz o tempo deixa de andar em degraus
de 0,25 s. O filtro de mediana passou a ser por tempo (MEDIANA_S): a 50 Hz continua pegando
~5 leituras; a 4 Hz pega só a atual, porque uma mediana de 5 leituras ali cobriria 1,25 s e
atrasaria a curva justamente no trecho que a regra mede.
"""
import math
import statistics as st
from collections import deque

# ---------------- Calibração (ajuste aqui) ----------------
FATOR = -324.9           # contagens do HX711 por grama (calibração 6, 21/11/2026)
TARA_RAW = -278103       # leitura com a garrafa VAZIA na base (o app tem botão de tara)

# ---------------- Regra gole x descarte ----------------
MIN_SAIDA_G = 5.0        # saiu menos que isso = só levantou
INCL_MIN_CONSUMO = 45.0  # abaixo disso não dá para beber nem despejar
REABAST_MIN_G = 20.0     # aumento que conta como reabastecimento
FRAC_DESCARTE = 0.70     # saiu >= 70% da água -> candidato a descarte
DESCARTE_GRANDE_G = 250.0  # acima disso é descarte (maior gole visto: 188 g)
T_DESCARTE_S = 0.70      # 30°->80° mais rápido que isso: descarte
T_GOLE_S = 0.80          # mais lento que isso (ou nunca passou de 80°): gole
PERGUNTAR_NA_ZONA = False  # True: na zona difícil o app sempre pergunta (o tempo vira só sugestão)
MAX_ZERADAS_S = 1.5      # IMU zerada por mais que isso durante o evento -> incerto
INTERPOLAR = True        # False: volta ao tempo da 1ª leitura acima de 30°/80° (comportamento antigo)
MEDIANA_S = 0.10         # janela do filtro de mediana da inclinação (s); ~5 leituras a 50 Hz

# ---------------- Detecção do evento ----------------
INCL_INICIO = 20.0       # inclinação que abre um evento
DESVIO_INICIO_G = 15.0   # ou o peso se afastar tanto do nível estável
INCL_EM_PE = 10.0        # para fechar: garrafa em pé...
JANELA_S = 1.0           # ...por este tempo...
ESTAVEL_FAIXA_G = 4.0    # ...com o peso variando no máximo isso...
GIRO_PARADO = 2.0        # ...e o giroscópio quase parado (°/s, mediana). Na mão fica > 3,5
TIMEOUT_EVENTO_S = 60.0  # evento que não estabiliza é fechado mesmo assim
PESO_VALIDO_G = (-700.0, 2500.0)  # fora disso é falha do HX711 (ex.: leitura -1 por mau contato)
# ---------------------------------------------------------------------


class Detector:
    def __init__(self, tara_raw=TARA_RAW, fator=FATOR):
        self.tara_raw = tara_raw
        self.fator = fator
        self.estado = "BASE"          # BASE | EVENTO
        self.jan = deque()            # (t, g, raw, incl, giro) da última JANELA_S
        self.nivel = None             # último peso estável na base (g)
        self.ref = None               # vetor do acelerômetro com a garrafa em pé
        self.ult_a = None             # última leitura válida do acelerômetro
        self.pesos_invalidos = 0
        self.incl_atual = 0.0
        self.hist_incl = deque(maxlen=5)   # (t, inclinação crua) das leituras dentro de MEDIANA_S
        self.ult_incl = None               # (t, inclinação filtrada) da leitura anterior
        self.ev = None

    # ---------- utilidades ----------
    def gramas(self, raw):
        return (raw - self.tara_raw) / self.fator

    def _incl(self, a):
        r = self.ref
        na = math.sqrt(sum(x * x for x in a))
        nr = math.sqrt(sum(x * x for x in r))
        c = sum(x * y for x, y in zip(a, r)) / (na * nr)
        return math.degrees(math.acos(max(-1.0, min(1.0, c))))

    def _janela_parada(self):
        """Garrafa em pé, parada e com peso estável durante toda a última JANELA_S."""
        if len(self.jan) < 3 or self.jan[-1][0] - self.jan[0][0] < JANELA_S * 0.9:
            return False
        gs = [x[1] for x in self.jan]
        return (max(gs) - min(gs) <= ESTAVEL_FAIXA_G
                and max(x[3] for x in self.jan) < INCL_EM_PE
                and st.median(x[4] for x in self.jan) < GIRO_PARADO)

    def peso_atual(self):
        """Peso de água na garrafa (g), ou None se ela está em movimento."""
        if self.estado != "BASE" or not self.jan:
            return None
        return self.nivel if self.nivel is not None else st.median(x[1] for x in self.jan)

    def _peso_estavel(self):
        if len(self.jan) < 3 or self.jan[-1][0] - self.jan[0][0] < JANELA_S * 0.9:
            return False
        gs = [x[1] for x in self.jan]
        return max(gs) - min(gs) <= ESTAVEL_FAIXA_G

    def motivo_tara(self):
        """Por que a tara ainda não pode ser feita (texto para a página), ou None se pode."""
        if self.estado != "BASE":
            return "evento em andamento: deixe a garrafa em pé e parada na base"
        if len(self.jan) < 3 or self.jan[-1][0] - self.jan[0][0] < JANELA_S * 0.9:
            return "juntando leituras..."
        gs = [x[1] for x in self.jan]
        if max(gs) - min(gs) > ESTAVEL_FAIXA_G:
            return f"peso oscilando {max(gs) - min(gs):.0f} g em 1 s: não encoste na garrafa nem na mesa"
        return None

    def pode_tarar(self):
        return self.motivo_tara() is None

    def definir_tara(self):
        """Zera a balança com a leitura atual (garrafa vazia e parada na base)."""
        if not self.pode_tarar():
            return False
        self.tara_raw = st.median(x[2] for x in self.jan)
        self.jan.clear()
        self.nivel = None
        self.estado = "BASE"
        return True

    # ---------- entrada principal ----------
    def feed(self, s):
        """s: dict com t (segundos), peso_raw, ax, ay, az, gx, gy, gz. Retorna evento (dict) ou None."""
        t = s["t"]
        if self.jan and t < self.jan[-1][0]:      # relógio da ESP32 voltou (ela reiniciou): recomeça a janela
            self.jan.clear()
            if self.estado == "EVENTO":
                self.estado = "BASE"
        g = self.gramas(s["peso_raw"])
        if not PESO_VALIDO_G[0] < g < PESO_VALIDO_G[1] or s["peso_raw"] in (-1, 0):
            self.pesos_invalidos += 1           # HX711 falhou: ignora a leitura inteira
            return None
        raw = s["peso_raw"]
        a = (s["ax"], s["ay"], s["az"])
        # BMI160 com mau contato devolve tudo 0, ou tudo -1 (0xFFFF = -0,00006 g): |a| muito longe de 1 g
        zerada = not 0.3 < math.sqrt(a[0] ** 2 + a[1] ** 2 + a[2] ** 2) < 3.0
        if zerada:
            a = self.ult_a
        else:
            self.ult_a = a
        giro = 0.0 if zerada else math.sqrt(s.get("gx", 0) ** 2 + s.get("gy", 0) ** 2 + s.get("gz", 0) ** 2)
        if a is None:          # BMI160 ainda sem nenhuma leitura válida: guarda só o peso (permite a tara)
            self.jan.append((t, g, raw, 0.0, giro))
            while self.jan and t - self.jan[0][0] > JANELA_S:
                self.jan.popleft()
            return None
        if self.ref is None:
            self.ref = a
        self.hist_incl.append((t, self._incl(a)))
        while t - self.hist_incl[0][0] >= MEDIANA_S - 1e-6 and len(self.hist_incl) > 1:
            self.hist_incl.popleft()
        incl = st.median(x[1] for x in self.hist_incl)   # mediana nos últimos MEDIANA_S: tira picos
        self.incl_atual = incl
        anterior = self.ult_incl
        self.ult_incl = (t, incl)

        self.jan.append((t, g, raw, incl, giro))
        while self.jan and t - self.jan[0][0] > JANELA_S:
            self.jan.popleft()

        if self.estado == "BASE":
            parada = self._janela_parada()
            if parada:
                self.nivel = st.median(x[1] for x in self.jan)
                if incl < INCL_EM_PE:            # adapta a referência "em pé" devagar
                    self.ref = tuple(0.98 * r + 0.02 * x for r, x in zip(self.ref, a))
            ref_peso = self.nivel if self.nivel is not None else g
            if incl > INCL_INICIO or abs(g - ref_peso) > DESVIO_INICIO_G:
                if self.nivel is None:            # ainda não tinha nível estável
                    return None
                self.estado = "EVENTO"
                self.ev = {"t_inicio": t, "peso_antes": self.nivel, "incl_max": incl,
                           "t30": None, "t80": None, "t_incl60": 0.0, "t_ult": t,
                           "zeradas": 0, "t_zerada": 0.0,
                           # leitura anterior ao início: a 4 Hz o cruzamento de 30° pode estar nesse intervalo
                           "p_t": anterior[0] if anterior else None,
                           "p_incl": anterior[1] if anterior else None}
                self._acumula(t, incl, zerada)
            return None

        # EVENTO
        self._acumula(t, incl, zerada)
        ev = self.ev
        if self._janela_parada() or t - ev["t_inicio"] > TIMEOUT_EVENTO_S:
            depois = st.median(x[1] for x in self.jan)
            self.nivel = depois
            self.estado = "BASE"
            return self._classifica(ev, depois)
        return None

    def _acumula(self, t, incl, zerada):
        ev = self.ev
        dt = max(0.0, t - ev["t_ult"])            # max(): a ESP32 pode reiniciar o t_ms
        ev["t_ult"] = t
        ev["zeradas"] += zerada
        if zerada:
            ev["t_zerada"] += dt
        ev["incl_max"] = max(ev["incl_max"], incl)
        if incl > 60:
            ev["t_incl60"] += dt
        if ev["t30"] is None and incl > 30:
            ev["t30"] = self._cruzamento(30.0, ev["p_t"], ev["p_incl"], t, incl)
        if ev["t30"] is not None and ev["t80"] is None and incl > 80:
            ev["t80"] = self._cruzamento(80.0, ev["p_t"], ev["p_incl"], t, incl)
        ev["p_t"], ev["p_incl"] = t, incl

    @staticmethod
    def _cruzamento(limiar, t0, i0, t1, i1):
        """Instante em que a inclinação passou por `limiar` entre (t0, i0) e (t1, i1), por interpolação
        linear. Sem leitura anterior utilizável (ou com INTERPOLAR = False), fica o instante t1."""
        if not INTERPOLAR or t0 is None or i0 is None or not (i0 <= limiar < i1) or not 0 < t1 - t0 <= 1.0:
            return t1
        return t0 + (limiar - i0) * (t1 - t0) / (i1 - i0)

    def _classifica(self, ev, depois):
        antes = ev["peso_antes"]
        saiu = antes - depois
        incl = ev["incl_max"]
        t3080 = (ev["t80"] - ev["t30"]) if ev["t80"] is not None else None
        frac = saiu / antes if antes > 1 else 1.0
        sugestao = None
        zona = False

        if saiu <= -REABAST_MIN_G:
            tipo = "reabastecimento"
        elif saiu < MIN_SAIDA_G or incl < INCL_MIN_CONSUMO:
            tipo = "levantou"
        elif ev["t_zerada"] > MAX_ZERADAS_S:
            tipo = "incerto"                      # sensor de movimento falhou na hora
        elif frac < FRAC_DESCARTE:
            tipo = "gole"
        elif saiu > DESCARTE_GRANDE_G:
            tipo = "descarte"
        else:                                     # zona difícil: decide pela velocidade
            zona = True
            if t3080 is not None and t3080 < T_DESCARTE_S:
                pelo_tempo = "descarte"
            elif t3080 is None or t3080 > T_GOLE_S:
                pelo_tempo = "gole"
            else:
                pelo_tempo = None
            if PERGUNTAR_NA_ZONA or pelo_tempo is None:
                tipo, sugestao = "incerto", pelo_tempo
            else:
                tipo = pelo_tempo

        return {"tipo": tipo, "saiu_g": round(saiu, 1),
                "peso_antes": round(antes, 1), "peso_depois": round(depois, 1),
                "incl_max": round(incl, 1), "t_incl60": round(ev["t_incl60"], 1),
                "t30_80": round(t3080, 2) if t3080 is not None else None,
                "zeradas": ev["zeradas"], "sugestao": sugestao, "zona": zona,
                "contado": tipo == "gole"}
