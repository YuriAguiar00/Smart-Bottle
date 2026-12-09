                               #!/usr/bin/env python3
"""
Smart Bottle - app web local.

    python smartbottle.py                         ao vivo (garrafa publicando no broker)
    python smartbottle.py --lan                   idem, e libera o acesso pelo celular na mesma rede
    python smartbottle.py --replay coleta.csv     sem garrafa: reproduz um CSV gravado pelo logger
    python smartbottle.py --replay coleta.csv --velocidade 10
    python smartbottle.py --teste                 ao vivo, começando do zero (não mexe no histórico real)
    python smartbottle.py --teste --alerta-min 2  idem, avisando após 2 min sem beber (para testar avisos)
    python smartbottle.py --simular --lan         sem garrafa: histórico e goles sintéticos (testar avisos no celular)

Versão 3 (protótipo novo, sensores na base): aceita o firmware 50 Hz (mensagens em lote,
formato "v":2) e o firmware antigo de 4 Hz. Calibração e regra ficam no topo de detector.py.

Depois abra no navegador o endereço que aparece no terminal (padrão http://127.0.0.1:8000).
Única dependência externa: paho-mqtt (pip install paho-mqtt).
"""
import argparse
import csv
import ipaddress
import json
import math
import os
import socket
import sqlite3
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta
from datetime import time as dtime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import detector as det

# =========================== CONFIGURAÇÃO ===========================
BROKER = "broker.hivemq.com"
PORTA_MQTT = 1883
# Tópico MQTT: vem da variável de ambiente SMARTBOTTLE_TOPICO (não fica no código).
# O broker é público e sem senha: o tópico é a única proteção. Use um nome longo e aleatório,
# IGUAL ao MQTT_TOPIC do firmware (secrets.h):
#   python -c "import secrets; print('smartbottle-' + secrets.token_urlsafe(18))"
TOPICO = os.environ.get("SMARTBOTTLE_TOPICO", "").strip()

# >>> IP / PORTA DA PÁGINA <<<
# "127.0.0.1" = só este computador abre a página (mais seguro, use na maior parte do tempo).
# "0.0.0.0"   = qualquer aparelho na mesma rede abre (ex.: celular). Equivale a rodar com --lan.
# Para fixar uma interface específica, coloque o IP dela aqui (ex.: "192.168.0.15").
HTTP_HOST = "127.0.0.1"
HTTP_PORTA = 8000

META_PADRAO_ML = 2000
PRAZO_DESFAZER_H = 24     # um descarte registrado pode ser desfeito por até 24 h

# >>> NOTIFICAÇÕES <<<
ALERTA_SEM_BEBER_MIN = 60   # avisa após esse tempo sem gole e repete a cada mesmo intervalo (--alerta-min muda)
ALERTA_PERTO_META = 0.80    # avisa 1x por dia quando o consumo de hoje passar dessa fração da meta
ALERTA_MEDIA_HORA = 9       # a partir dessa hora, avisa 1x por dia a média dos 3 dias anteriores
ALERTA_HORA_INICIO = 8      # "sem beber" e "média" só dentro desta janela (não acorda ninguém)
ALERTA_HORA_FIM = 23
ALERTA_ONLINE_S = 120       # "sem beber" só dispara se a garrafa mandou leitura nesse intervalo
VERIFICA_ALERTAS_S = 30
# Envio opcional pelo ntfy (celular, aba fechada): defina a variável de ambiente SMARTBOTTLE_NTFY
# com um tópico longo e aleatório (veja o LEIAME). Sem ela, nenhum aviso sai deste computador.
NTFY_SERVIDOR = "https://ntfy.sh"
# ====================================================================

PASTA = os.path.dirname(os.path.abspath(__file__))
PASTA_DADOS = os.path.join(PASTA, "dados")
ESTATICOS = {   # lista fechada de arquivos servidos: nenhum caminho vem do usuário
    "/": ("index.html", "text/html; charset=utf-8"),
    "/index.html": ("index.html", "text/html; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/style.css": ("style.css", "text/css; charset=utf-8"),
}
DIAS = ["Seg", "Ter", "Qua", "Qui", "Sex", "Sáb", "Dom"]
DIA_MAX_ATRAS = 30        # /api/dia só aceita os últimos 30 dias


# ---------------------- validação da entrada MQTT ----------------------
def _num(v, tipo, limite):
    if isinstance(v, bool):
        raise ValueError
    x = tipo(v)
    if not math.isfinite(x) or abs(x) > limite:
        raise ValueError
    return x


def valida(d):
    """Converte uma mensagem (dict) em amostra numérica. Qualquer coisa estranha -> None.
    O broker é público: qualquer pessoa pode publicar no tópico, então nada aqui é confiável."""
    if not isinstance(d, dict):
        return None
    try:
        s = {
            "peso_raw": _num(d["peso_raw"], int, 8_388_608),   # HX711 é 24 bits
            "ax": _num(d["ax"], float, 16), "ay": _num(d["ay"], float, 16),
            "az": _num(d["az"], float, 16),
            "gx": _num(d.get("gx", 0), float, 2000), "gy": _num(d.get("gy", 0), float, 2000),
            "gz": _num(d.get("gz", 0), float, 2000),
        }
        tm = d.get("t_ms")
        s["t_ms"] = _num(tm, int, 2**32) if tm not in (None, "") else None
    except (KeyError, TypeError, ValueError, OverflowError):
        return None
    return s


GIRO_LSB = 0.061          # °/s por contagem (BMI160 em ±2000 °/s), igual ao logger_v2
ACEL_LSB = 1 / 16384      # g por contagem (BMI160 em ±2 g)


def valida_lote(d):
    """Mensagem do firmware 50 Hz:
    {"v":2,"seq":N,"t":ms_da_1a,"dt":20,"p":peso_raw,"s":[[gx,gy,gz,ax,ay,az],...]} (inteiros crus).
    Devolve (seq, lista de amostras) ou None se qualquer coisa estiver fora do esperado."""
    try:
        seq = _num(d["seq"], int, 2**31)
        t0 = _num(d["t"], int, 2**32)
        dt = _num(d["dt"], int, 1000)
        peso = _num(d["p"], int, 8_388_608)
        lote = d["s"]
        if dt < 1 or not isinstance(lote, list) or not 1 <= len(lote) <= 10:
            return None
        amostras = []
        for i, v in enumerate(lote):
            if not isinstance(v, list) or len(v) != 6:
                return None
            gx, gy, gz, ax, ay, az = (_num(x, int, 32768) for x in v)
            amostras.append({"peso_raw": peso, "t_ms": t0 + i * dt,
                             "gx": round(gx * GIRO_LSB, 3), "gy": round(gy * GIRO_LSB, 3),
                             "gz": round(gz * GIRO_LSB, 3), "ax": round(ax * ACEL_LSB, 5),
                             "ay": round(ay * ACEL_LSB, 5), "az": round(az * ACEL_LSB, 5)})
    except (KeyError, TypeError, ValueError, OverflowError):
        return None
    return seq, amostras


def valida_payload(payload):
    """Devolve (seq ou None, lista de amostras) ou None."""
    if len(payload) > 512:
        return None
    try:
        d = json.loads(payload)
    except (ValueError, UnicodeDecodeError):
        return None
    if isinstance(d, dict) and d.get("v") == 2:
        return valida_lote(d)
    s = valida(d)                      # firmware antigo: uma leitura por mensagem
    return (None, [s]) if s else None


# ------------------------------- estado -------------------------------
class App:
    def __init__(self, modo, arquivo_db, arquivo_csv=None, alerta_min=ALERTA_SEM_BEBER_MIN, ntfy=None):
        self.modo = modo
        self.inicio = datetime.now()     # antes disso o app não estava ouvindo: não dá para dizer "sem beber"
        self.alerta_min = alerta_min
        self.ntfy = ntfy
        self.lock = threading.Lock()
        self.mqtt_ok = False
        self.ult_msg = None
        self.recebidas = 0
        self.descartadas = 0
        self.t0_mono = time.monotonic()

        self.db = sqlite3.connect(arquivo_db, check_same_thread=False)
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS eventos (
                id INTEGER PRIMARY KEY, ts TEXT NOT NULL, tipo TEXT NOT NULL,
                saiu_g REAL, peso_antes REAL, peso_depois REAL,
                incl_max REAL, t_incl60 REAL, contado INTEGER NOT NULL);
            CREATE TABLE IF NOT EXISTS config (chave TEXT PRIMARY KEY, valor TEXT NOT NULL);
            -- descartes informados pelo usuário e quanto de cada gole eles corrigiram
            CREATE TABLE IF NOT EXISTS descartes (
                id INTEGER PRIMARY KEY, ts TEXT NOT NULL, ml_informado REAL NOT NULL,
                ml_aplicado REAL NOT NULL, desfeito INTEGER NOT NULL DEFAULT 0);
            CREATE TABLE IF NOT EXISTS ajustes (
                descarte_id INTEGER NOT NULL, evento_id INTEGER NOT NULL, ml REAL NOT NULL);
            -- avisos gerados; `chave` impede repetir o mesmo aviso (ex.: "perto_meta:2026-11-29")
            CREATE TABLE IF NOT EXISTS notificacoes (
                id INTEGER PRIMARY KEY, ts TEXT NOT NULL, tipo TEXT NOT NULL, chave TEXT NOT NULL UNIQUE,
                titulo TEXT NOT NULL, texto TEXT NOT NULL);
        """)
        colunas = [c[1] for c in self.db.execute("PRAGMA table_info(eventos)")]
        if "descontado_g" not in colunas:   # banco criado pela versão anterior do app
            self.db.execute("ALTER TABLE eventos ADD COLUMN descontado_g REAL NOT NULL DEFAULT 0")
        # colunas da versão 3 (bancos antigos continuam funcionando)
        for nome, tipo_sql in (("t30_80", "REAL"), ("zona", "INTEGER NOT NULL DEFAULT 0"),
                               ("sugestao", "TEXT"), ("tipo_sensor", "TEXT"),
                               ("resolvido", "INTEGER NOT NULL DEFAULT 0")):
            if nome not in colunas:
                self.db.execute(f"ALTER TABLE eventos ADD COLUMN {nome} {tipo_sql}")
        self.db.commit()
        self.meta = int(self._cfg("meta_ml", META_PADRAO_ML))
        self.det = det.Detector(tara_raw=float(self._cfg("tara_raw", det.TARA_RAW)))

        self.csv_f = self.csv_w = None
        if arquivo_csv:
            self.csv_f = open(arquivo_csv, "w", newline="", encoding="utf-8")
            self.csv_w = csv.writer(self.csv_f)
            self.csv_w.writerow(["t_pc", "t_ms", "peso_raw", "gx", "gy", "gz", "ax", "ay", "az", "seq"])

    def _cfg(self, chave, padrao):
        r = self.db.execute("SELECT valor FROM config WHERE chave=?", (chave,)).fetchone()
        return r[0] if r else padrao

    def _set_cfg(self, chave, valor):
        self.db.execute("INSERT OR REPLACE INTO config VALUES (?, ?)", (chave, str(valor)))
        self.db.commit()

    def processa(self, amostras, seq=None):
        with self.lock:
            self.ult_msg = time.time()
            self.recebidas += 1
            for s in amostras:
                self._amostra(s, seq)
            if self.csv_f:
                self.csv_f.flush()

    def _amostra(self, s, seq):
        s["t"] = s["t_ms"] / 1000 if s.get("t_ms") is not None else time.monotonic() - self.t0_mono
        if self.csv_w:   # só números validados chegam aqui: sem injeção de fórmula no CSV
            self.csv_w.writerow([datetime.now().isoformat(timespec="milliseconds"), s["t_ms"],
                                 s["peso_raw"], s["gx"], s["gy"], s["gz"], s["ax"], s["ay"], s["az"],
                                 "" if seq is None else seq])
        ev = self.det.feed(s)
        if ev:
            ts = datetime.now().isoformat(timespec="seconds")
            self.db.execute(
                "INSERT INTO eventos (ts, tipo, saiu_g, peso_antes, peso_depois, incl_max, t_incl60, contado,"
                " t30_80, zona, sugestao, tipo_sensor) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                (ts, ev["tipo"], ev["saiu_g"], ev["peso_antes"], ev["peso_depois"],
                 ev["incl_max"], ev["t_incl60"], int(ev["contado"]),
                 ev["t30_80"], int(ev["zona"]), ev["sugestao"], ev["tipo"]))
            self.db.commit()
            t3080 = f"{ev['t30_80']:.2f} s" if ev["t30_80"] is not None else "  -   "
            extra = " (zona difícil)" if ev["zona"] else ""
            print(f"[evento] {ts}  {ev['tipo']:15s} saiu={ev['saiu_g']:7.1f} g  incl_max={ev['incl_max']:5.1f}°"
                  f"  30->80°={t3080}{extra}")

    def resolve_evento(self, evento_id, como):
        """O usuário diz se um evento de hoje foi gole ou descarte (incerto, ou correção de gole/descarte)."""
        with self.lock:
            r = self.db.execute("SELECT ts, tipo, descontado_g, COALESCE(tipo_sensor, tipo) FROM eventos"
                                " WHERE id = ?", (evento_id,)).fetchone()
            if not r or r[0][:10] != datetime.now().date().isoformat():
                return "evento não encontrado ou não é de hoje"
            if r[3] not in ("gole", "descarte", "incerto"):
                return "só gole, descarte ou incerto podem ser trocados"
            if r[2] > 0.05:
                return "desfaça antes o descarte registrado que usou este gole"
            with self.db:
                self.db.execute("UPDATE eventos SET tipo = ?, contado = ?, resolvido = 1 WHERE id = ?",
                                (como, int(como == "gole"), evento_id))
            print(f"[evento] {evento_id} marcado pelo usuário como {como}")
            return None

    def sim_nivel(self):
        """Água na garrafa no modo simulação (fica na tabela config: o simular_evento.py também mexe)."""
        try:
            return max(0.0, min(SIM_NIVEL_MAX_ML, float(self._cfg("sim_nivel_ml", SIM_NIVEL_INICIAL_ML))))
        except ValueError:
            return float(SIM_NIVEL_INICIAL_ML)

    def define_sim_nivel(self, ml, somar=False, registrar=False):
        """Define o nível simulado (ou soma `ml` a ele, com somar=True), tudo dentro do lock.
        Com registrar=True, um AUMENTO vira evento "reabastecimento", como a garrafa real registraria
        (uma redução sem evento é só ajuste: gole e descarte entram como eventos próprios)."""
        with self.lock:
            antes = self.sim_nivel()
            novo = round(max(0.0, min(SIM_NIVEL_MAX_ML, antes + ml if somar else ml)), 1)
            if registrar and novo - antes >= 1:
                ts = datetime.now().isoformat(timespec="seconds")
                self.db.execute(
                    "INSERT INTO eventos (ts, tipo, saiu_g, peso_antes, peso_depois, incl_max, t_incl60, contado,"
                    " tipo_sensor) VALUES (?, 'reabastecimento', ?, ?, ?, 15, 0, 0, 'reabastecimento')",
                    (ts, round(antes - novo, 1), antes, novo))
                print(f"[simulação] reabasteceu {novo - antes:.0f} ml (garrafa com {novo:.0f} ml)")
            self._set_cfg("sim_nivel_ml", novo)

    def evento_simulado(self, tipo, ml):
        """Gole/descarte sintético que sai do nível simulado (limitado à água que havia)."""
        with self.lock:
            antes = self.sim_nivel()
            ml = min(float(ml), antes)
            if ml < 1:
                return
            self.db.execute(
                "INSERT INTO eventos (ts, tipo, saiu_g, peso_antes, peso_depois, incl_max, t_incl60, contado,"
                " tipo_sensor) VALUES (?, ?, ?, ?, ?, 90, 1, ?, ?)",
                (datetime.now().isoformat(timespec="seconds"), tipo, ml, antes, antes - ml,
                 int(tipo == "gole"), tipo))
            self._set_cfg("sim_nivel_ml", round(antes - ml, 1))

    def define_meta(self, ml):
        with self.lock:
            self.meta = ml
            self._set_cfg("meta_ml", ml)

    def tara(self):
        with self.lock:
            if not self.det.definir_tara():
                return False
            self._set_cfg("tara_raw", self.det.tara_raw)
            return True

    def registra_descarte(self, ml):
        """O usuário informa que `ml` saíram como descarte, não como consumo.
        O valor é descontado dos goles de hoje, do mais recente para o mais antigo,
        e tudo que é calculado a partir deles (total, gráficos, último gole) se corrige sozinho."""
        with self.lock:
            agora = datetime.now()
            goles = self.db.execute(
                "SELECT id, saiu_g - descontado_g FROM eventos WHERE contado = 1 AND ts >= ?"
                " AND saiu_g - descontado_g > 0.05 ORDER BY ts DESC, id DESC",
                (agora.date().isoformat(),)).fetchall()
            if not goles:
                return None
            restante, ajustes = ml, []
            for evento_id, livre in goles:
                if restante <= 0.05:
                    break
                usa = round(min(livre, restante), 1)
                ajustes.append((evento_id, usa))
                restante -= usa
            aplicado = round(sum(u for _, u in ajustes), 1)
            with self.db:   # transação: ou aplica tudo, ou nada
                cur = self.db.execute(
                    "INSERT INTO descartes (ts, ml_informado, ml_aplicado) VALUES (?, ?, ?)",
                    (agora.isoformat(timespec="seconds"), ml, aplicado))
                for evento_id, usa in ajustes:
                    self.db.execute("UPDATE eventos SET descontado_g = descontado_g + ? WHERE id = ?",
                                    (usa, evento_id))
                    self.db.execute("INSERT INTO ajustes VALUES (?, ?, ?)", (cur.lastrowid, evento_id, usa))
            print(f"[descarte] {ml} ml informados, {aplicado} ml descontados de {len(ajustes)} gole(s)")
            return {"id": cur.lastrowid, "aplicado_ml": aplicado,
                    "nao_aplicado_ml": round(max(0.0, ml - aplicado), 1), "goles_afetados": len(ajustes)}

    def desfaz_descarte(self, descarte_id):
        with self.lock:
            r = self.db.execute("SELECT ts, desfeito FROM descartes WHERE id = ?", (descarte_id,)).fetchone()
            limite = datetime.now() - timedelta(hours=PRAZO_DESFAZER_H)
            if not r or r[1] or datetime.fromisoformat(r[0]) < limite:
                return False
            with self.db:
                for evento_id, ml in self.db.execute(
                        "SELECT evento_id, ml FROM ajustes WHERE descarte_id = ?", (descarte_id,)).fetchall():
                    self.db.execute("UPDATE eventos SET descontado_g = MAX(0, descontado_g - ?) WHERE id = ?",
                                    (ml, evento_id))
                self.db.execute("DELETE FROM ajustes WHERE descarte_id = ?", (descarte_id,))
                self.db.execute("UPDATE descartes SET desfeito = 1 WHERE id = ?", (descarte_id,))
            print(f"[descarte] registro {descarte_id} desfeito")
            return True

    # --------------------------- notificações ---------------------------
    def _consumo_dia(self, dia):
        """ml bebidos no dia (mesma conta do estado(): gole contado menos o que virou descarte)."""
        return self.db.execute(
            "SELECT COALESCE(SUM(MAX(0, saiu_g - descontado_g)), 0) FROM eventos"
            " WHERE contado = 1 AND ts >= ? AND ts < ?",
            (dia.isoformat(), (dia + timedelta(days=1)).isoformat())).fetchone()[0]

    def _ultimo_gole(self, dia):
        r = self.db.execute("SELECT MAX(ts) FROM eventos WHERE contado = 1 AND saiu_g - descontado_g > 0.05"
                            " AND ts >= ?", (dia.isoformat(),)).fetchone()
        return datetime.fromisoformat(r[0]) if r and r[0] else None

    def _notifica(self, agora, chave, tipo, titulo, texto):
        cur = self.db.execute("INSERT OR IGNORE INTO notificacoes (ts, tipo, chave, titulo, texto)"
                              " VALUES (?, ?, ?, ?, ?)",
                              (agora.isoformat(timespec="seconds"), tipo, chave, titulo, texto))
        self.db.commit()
        if cur.rowcount == 0:            # esse aviso já tinha sido dado
            return None
        print(f"[aviso] {agora:%H:%M}  {titulo} {texto}")
        return {"tipo": tipo, "titulo": titulo, "texto": texto}

    def verifica_alertas(self, agora=None):
        """Aplica as três regras. Roda a cada VERIFICA_ALERTAS_S, com ou sem página aberta.
        Devolve os avisos novos, para quem chamou enviar por fora (ntfy) sem segurar o lock."""
        agora = agora or datetime.now()
        hoje = agora.date()
        novos = []
        with self.lock:
            total = self._consumo_dia(hoje)
            na_janela = ALERTA_HORA_INICIO <= agora.hour < ALERTA_HORA_FIM

            # 1) falta pouco para a meta (1x por dia)
            if self.meta * ALERTA_PERTO_META <= total < self.meta:
                novos.append(self._notifica(
                    agora, f"perto_meta:{hoje}", "perto_meta", "Falta pouco para a meta!",
                    f"Faltam {_ml(self.meta - total)} para os {_ml(self.meta)} de hoje."))

            # 2) tempo sem beber (repete a cada alerta_min enquanto não houver gole novo)
            online = self.ult_msg is not None and time.time() - self.ult_msg < ALERTA_ONLINE_S
            if na_janela and online and total < self.meta:
                ult = self._ultimo_gole(hoje)
                inicio_janela = datetime.combine(hoje, dtime(ALERTA_HORA_INICIO))
                ref = max(x for x in (ult, inicio_janela, self.inicio) if x is not None)
                minutos = (agora - ref).total_seconds() / 60
                if minutos >= self.alerta_min:
                    n = int(minutos // self.alerta_min)
                    texto = (f"Último gole às {ult:%H:%M} (há {_duracao(agora - ult)})." if ult
                             else f"Nenhum gole registrado desde {ref:%H:%M}.")
                    novos.append(self._notifica(
                        agora, f"sem_beber:{ref.isoformat(timespec='seconds')}:{n}", "sem_beber",
                        "Hora de beber água", texto + f" Faltam {_ml(self.meta - total)} para a meta."))

            # 3) média dos 3 dias anteriores (dias completos; só conta dia com registro), 1x por dia
            if na_janela and agora.hour >= ALERTA_MEDIA_HORA:
                dias = [self._consumo_dia(hoje - timedelta(days=i)) for i in (1, 2, 3)]
                usados = [v for v in dias if v > 0.5]
                if usados:
                    media = sum(usados) / len(usados)
                    texto = f"Você bebeu em média {_ml(media)} por dia (meta {_ml(self.meta)}). "
                    texto += ("Acima da meta, continue assim." if media >= self.meta
                              else f"Ficou {_ml(self.meta - media)} abaixo da meta por dia.")
                    if len(usados) < 3:
                        texto += f" Contei {len(usados)} de 3 dias: os outros não têm registro."
                    novos.append(self._notifica(agora, f"media3:{hoje}", "media3",
                                                "Média dos últimos 3 dias", texto))
        return [n for n in novos if n]

    def dia(self, d):
        """Tudo o que aconteceu num dia (para o detalhe do Histórico). `d` já validado (date)."""
        ini, fim = d.isoformat(), (d + timedelta(days=1)).isoformat()
        with self.lock:
            rows = self.db.execute(
                "SELECT ts, tipo, saiu_g, contado, descontado_g, peso_antes, peso_depois FROM eventos"
                " WHERE ts >= ? AND ts < ? ORDER BY ts, id", (ini, fim)).fetchall()
            manuais = self.db.execute(
                "SELECT ts, ml_aplicado FROM descartes WHERE ts >= ? AND ts < ? AND desfeito = 0"
                " ORDER BY ts, id", (ini, fim)).fetchall()
            meta = self.meta
        eventos = []
        for ts, tipo, saiu, contado, desc, antes, depois in rows:
            consumo = max(0.0, saiu - desc) if contado else 0.0
            eventos.append({"ts": ts, "hora": ts[11:16], "tipo": tipo, "saiu_ml": round(saiu, 1),
                            "consumo_ml": round(consumo, 1), "descontado_ml": round(desc, 1),
                            # nível da garrafa antes/depois do movimento (balança): base do gráfico de nível
                            "antes_ml": round(max(0.0, antes), 1) if antes is not None else None,
                            "depois_ml": round(max(0.0, depois), 1) if depois is not None else None})
        for ts, ml in manuais:
            eventos.append({"ts": ts, "hora": ts[11:16], "tipo": "descarte_manual", "saiu_ml": round(ml, 1),
                            "consumo_ml": 0.0, "descontado_ml": 0.0, "antes_ml": None, "depois_ml": None})
        eventos.sort(key=lambda e: e["ts"])
        # totais do dia: consumo (já corrigido), descarte (sensor + registrado à mão) e reabastecido
        totais = {"consumo_ml": round(sum(e["consumo_ml"] for e in eventos)),
                  "descarte_ml": round(sum(e["saiu_ml"] for e in eventos
                                           if e["tipo"] in ("descarte", "descarte_manual"))),
                  "reabastecido_ml": round(sum(-e["saiu_ml"] for e in eventos if e["tipo"] == "reabastecimento"))}
        return {"dia": ini, "rotulo": "Hoje" if d == datetime.now().date() else
                f"{DIAS[d.weekday()]}, {d.day:02d}/{d.month:02d}",
                "meta_ml": meta, "total_ml": totais["consumo_ml"], "totais": totais, "eventos": eventos}

    def estado(self):
        with self.lock:
            agora = datetime.now()
            hoje = agora.date().isoformat()
            ini_semana = (agora.date() - timedelta(days=6)).isoformat()
            rows = self.db.execute(
                "SELECT id, ts, tipo, saiu_g, incl_max, contado, descontado_g, zona, sugestao,"
                " COALESCE(tipo_sensor, tipo), resolvido, t30_80 FROM eventos"
                " WHERE ts >= ? ORDER BY ts, id", (ini_semana,)).fetchall()
            # registros de hoje + os de ontem que ainda estão no prazo de desfazer
            limite = agora - timedelta(hours=PRAZO_DESFAZER_H)
            manuais = self.db.execute(
                "SELECT id, ts, ml_informado, ml_aplicado FROM descartes"
                " WHERE (ts >= ? OR ts >= ?) AND desfeito = 0",
                (hoje, limite.isoformat(timespec="seconds"))).fetchall()

            por_dia = {(agora.date() - timedelta(days=i)).isoformat(): 0.0 for i in range(7)}
            por_hora = [0.0] * 24
            eventos_hoje, ultimo_gole = [], None
            descarte_sensor = 0.0   # descartes detectados pela garrafa (os registrados à mão somam abaixo)
            for eid, ts, tipo, saiu, incl, contado, desc, zona, sug, tipo_sensor, resolvido, t3080 in rows:
                dia = ts[:10]
                consumo = max(0.0, saiu - desc) if contado else 0.0   # gole já corrigido pelos descartes
                if dia in por_dia:
                    por_dia[dia] += consumo
                if dia == hoje:
                    if tipo == "descarte" and saiu > 0:
                        descarte_sensor += saiu
                    eventos_hoje.append({"origem": "sensor", "id": eid, "ts": ts, "hora": ts[11:16],
                                         "tipo": tipo, "saiu_g": saiu, "incl_max": incl,
                                         "contado": bool(contado), "descontado_g": round(desc, 1),
                                         "consumo_ml": round(consumo, 1), "zona": bool(zona),
                                         "sugestao": sug, "tipo_sensor": tipo_sensor,
                                         "resolvido": bool(resolvido), "t30_80": t3080})
                    if consumo > 0.05:
                        por_hora[int(ts[11:13])] += consumo
                        ultimo_gole = {"hora": ts[11:16], "ts": ts, "ml": round(consumo),
                                       "ml_original": round(saiu), "descontado": round(desc)}
            for did, ts, informado, aplicado in manuais:
                quando = datetime.fromisoformat(ts)
                expira = quando + timedelta(hours=PRAZO_DESFAZER_H)
                eventos_hoje.append({"origem": "manual", "id": did, "ts": ts,
                                     "hora": ts[11:16] if ts[:10] == hoje else "ontem " + ts[11:16],
                                     "tipo": "descarte_manual", "ml_informado": informado,
                                     "ml_aplicado": aplicado, "pode_desfazer": expira > agora,
                                     "desfazer_ate": expira.strftime("%d/%m %H:%M")})
            eventos_hoje.sort(key=lambda e: (e["ts"], e["origem"] == "manual", e["id"]), reverse=True)

            total = por_dia[hoje]
            semana = []
            for i in range(6, -1, -1):
                d = agora.date() - timedelta(days=i)
                semana.append({"dia": d.isoformat(), "rotulo": "Hoje" if i == 0 else DIAS[d.weekday()],
                               "dia_mes": d.day, "total_ml": round(por_dia[d.isoformat()])})
            dias_uso = [v for v in por_dia.values() if v > 0]

            avisos = [{"id": i, "ts": ts, "hora": ts[11:16], "tipo": tipo, "titulo": tit, "texto": txt}
                      for i, ts, tipo, tit, txt in self.db.execute(
                          "SELECT id, ts, tipo, titulo, texto FROM notificacoes WHERE ts >= ?"
                          " ORDER BY id DESC LIMIT 20", (hoje,))]

            # média dos 3 dias anteriores (mesma conta do aviso "média de 3 dias": só dias com registro)
            dias3 = [self._consumo_dia(agora.date() - timedelta(days=i)) for i in (1, 2, 3)]
            usados3 = [v for v in dias3 if v > 0.5]
            media3 = {"media_ml": round(sum(usados3) / len(usados3)) if usados3 else None, "dias": len(usados3)}

            idade = time.time() - self.ult_msg if self.ult_msg else None
            online = idade is not None and idade < 5
            simulacao = self.modo == "simulação"
            peso = self.sim_nivel() if simulacao else self.det.peso_atual()
            return {
                "agora": agora.isoformat(timespec="seconds"),
                "conexao": {"modo": self.modo, "broker": BROKER if self.modo == "ao vivo" else None,
                            "mqtt": self.mqtt_ok, "online": online,
                            "ultima_msg_s": round(idade, 1) if idade is not None else None,
                            "recebidas": self.recebidas, "descartadas": self.descartadas},
                "garrafa": {"na_base": simulacao or self.det.estado == "BASE",
                            "peso_g": round(peso, 1) if peso is not None else None,
                            "incl": 0.0 if simulacao else round(self.det.incl_atual, 1),
                            "pode_tarar": False if simulacao else self.det.pode_tarar(),
                            "motivo_tara": "não se aplica na simulação" if simulacao else self.det.motivo_tara(),
                            "simulada": simulacao},
                "meta_ml": self.meta,
                "hoje": {"total_ml": round(total), "faltam_ml": max(0, round(self.meta - total)),
                         "ultimo_gole": ultimo_gole, "por_hora": [round(x) for x in por_hora],
                         "descartado_ml": round(descarte_sensor + sum(m[3] for m in manuais if m[1][:10] == hoje)),
                         "eventos": eventos_hoje[:40]},
                "semana": semana,
                "media_ml": round(sum(dias_uso) / len(dias_uso)) if dias_uso else 0,
                "dias_meta": sum(1 for v in por_dia.values() if v >= self.meta),
                "media3": media3,
                "notificacoes": avisos,
                # o nome do tópico ntfy NÃO vai para a página: com --lan qualquer um na rede leria a API
                "alertas": {"sem_beber_min": self.alerta_min, "hora_inicio": ALERTA_HORA_INICIO,
                            "hora_fim": ALERTA_HORA_FIM, "perto_meta_pct": round(ALERTA_PERTO_META * 100),
                            "media_hora": ALERTA_MEDIA_HORA, "ntfy": bool(self.ntfy)},
            }


def _ml(x):
    return f"{round(x):,} ml".replace(",", ".")


def _duracao(td):
    m = int(td.total_seconds() // 60)
    return f"{m} min" if m < 60 else f"{m // 60} h {m % 60:02d} min"


# ------------------------------- avisos -------------------------------
def topico_ntfy():
    """Lê o tópico ntfy da variável de ambiente. No ntfy.sh público, quem souber o nome do tópico
    lê os avisos (e pode mandar avisos falsos): o nome é o segredo, então exige um nome longo e aleatório."""
    t = os.environ.get("SMARTBOTTLE_NTFY", "").strip()
    if not t:
        return None
    if not (20 <= len(t) <= 64 and all(c.isascii() and (c.isalnum() or c in "-_") for c in t)):
        print("[ntfy] SMARTBOTTLE_NTFY ignorada: use 20 a 64 caracteres (letras, números, - ou _), "
              "gerados aleatoriamente. Veja o LEIAME.")
        return None
    if not NTFY_SERVIDOR.startswith("https://"):
        print("[ntfy] NTFY_SERVIDOR precisa ser https://; envio desligado.")
        return None
    return t


def envia_ntfy(topico, avisos):
    for a in avisos:
        corpo = json.dumps({"topic": topico, "title": a["titulo"], "message": a["texto"],
                            "tags": ["droplet"], "priority": 4 if a["tipo"] == "sem_beber" else 3}).encode()
        req = urllib.request.Request(NTFY_SERVIDOR, data=corpo, method="POST",
                                     headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=5) as r:
                r.read(256)
        except (urllib.error.URLError, OSError, ValueError) as e:
            print(f"[ntfy] falha ao enviar '{a['titulo']}': {e}")


def inicia_alertas(app):
    def roda():
        while True:
            try:
                novos = app.verifica_alertas()
                if novos and app.ntfy:
                    envia_ntfy(app.ntfy, novos)
            except Exception as e:        # um erro aqui não pode derrubar o app
                print("[aviso] erro ao verificar avisos:", repr(e))
            time.sleep(VERIFICA_ALERTAS_S)
    threading.Thread(target=roda, daemon=True).start()


# ------------------------------- fontes -------------------------------
def exige_topico():
    if len(TOPICO) < 16 or any(c in TOPICO for c in "#+$") or "CHANGE_ME" in TOPICO:
        sys.exit("Defina a variável de ambiente SMARTBOTTLE_TOPICO com um tópico longo e aleatório (mín. 16 caracteres, sem # + $), IGUAL ao MQTT_TOPIC do firmware (secrets.h). Veja o LEIAME.")


def inicia_mqtt(app):
    exige_topico()
    try:
        import paho.mqtt.client as mqtt
    except ImportError:
        sys.exit("Falta a biblioteca paho-mqtt. Instale com:  pip install paho-mqtt")
    try:
        cli = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2)
    except AttributeError:          # paho-mqtt 1.x
        cli = mqtt.Client()

    def on_connect(client, userdata, flags, rc, properties=None):
        falhou = getattr(rc, "is_failure", rc != 0)
        app.mqtt_ok = not falhou
        if falhou:
            print("[mqtt] conexão recusada:", rc)
            return
        client.subscribe(TOPICO)    # tópico exato, sem curingas
        print(f"[mqtt] conectado a {BROKER}, assinando '{TOPICO}'")

    def on_disconnect(client, userdata, *args):
        app.mqtt_ok = False
        print("[mqtt] desconectado; tentando reconectar...")

    def on_message(client, userdata, msg):
        if msg.topic != TOPICO:
            return
        r = valida_payload(msg.payload)
        if r is None:
            app.descartadas += 1
            return
        seq, amostras = r
        app.processa(amostras, seq)

    cli.on_connect, cli.on_disconnect, cli.on_message = on_connect, on_disconnect, on_message
    cli.reconnect_delay_set(1, 30)
    cli.connect_async(BROKER, PORTA_MQTT, 60)
    cli.loop_start()


SIM_HISTORICO_ML = (1800, 2300, 1500)   # ontem, anteontem, 3 dias atrás
SIM_HOJE_ML = (500, 450, 500)           # goles de hoje antes de abrir (1.450 ml = 72% de 2.000)
SIM_GOLE_ML = 200                       # gole simulado depois de 2 min (passa de 80%: "perto da meta")
SIM_NIVEL_INICIAL_ML = 750              # nível padrão se a config estiver vazia
SIM_CAPACIDADE_ML = 1000                # garrafa simulada: reabastecer enche até aqui
SIM_NIVEL_MAX_ML = 2000


def inicia_simulacao(app):
    """Sem garrafa e sem MQTT: grava eventos sintéticos para disparar os três avisos em poucos minutos.
    - na 1ª verificação: "média de 3 dias" e "sem beber" (último gole foi há 90 min)
    - após 2 min: um gole de 200 ml -> "perto da meta"; o "sem beber" recomeça a contar desse gole
    O nível da garrafa é coerente: cada gole sai do nível, e a garrafa é reabastecida (até
    SIM_CAPACIDADE_ML) 20 min antes de um gole maior do que a água que havia."""
    agora = datetime.now()
    nivel = [0.0]

    def grava(ts, tipo, saiu, antes, depois):
        app.db.execute(
            "INSERT INTO eventos (ts, tipo, saiu_g, peso_antes, peso_depois, incl_max, t_incl60, contado,"
            " tipo_sensor) VALUES (?, ?, ?, ?, ?, ?, 1, ?, ?)",
            (ts.isoformat(timespec="seconds"), tipo, float(saiu), round(antes, 1), round(depois, 1),
             90 if tipo == "gole" else 15, int(tipo == "gole"), tipo))

    def gole(ts, ml):
        if nivel[0] < ml:                            # enche antes de beber
            grava(ts - timedelta(minutes=20), "reabastecimento", nivel[0] - SIM_CAPACIDADE_ML,
                  nivel[0], SIM_CAPACIDADE_ML)
            nivel[0] = SIM_CAPACIDADE_ML
        grava(ts, "gole", ml, nivel[0], nivel[0] - ml)
        nivel[0] -= ml

    with app.lock:
        for dias, total in reversed(list(enumerate(SIM_HISTORICO_ML, start=1))):
            dia = datetime.combine(agora.date() - timedelta(days=dias), dtime(9))
            nivel[0] = 0.0                           # cada dia começa com a garrafa vazia
            for i in range(4):                       # 4 goles espalhados das 9h às 18h
                gole(dia + timedelta(hours=3 * i), total / 4)
        nivel[0] = 0.0
        for i, ml in enumerate(SIM_HOJE_ML):         # goles de hoje: há 3h30, 2h30 e 1h30
            gole(agora - timedelta(minutes=210 - 60 * i), ml)
        app.db.commit()
        app.inicio = datetime.combine(agora.date(), dtime(0))   # o histórico de hoje "existe" desde 0h
    app.define_sim_nivel(nivel[0])
    app.mqtt_ok = True
    print(f"[simulação] 3 dias de histórico e {sum(SIM_HOJE_ML)} ml hoje; garrafa com {nivel[0]:.0f} ml;"
          f" gole de {SIM_GOLE_ML} ml em 2 min")

    def roda():
        t0 = time.monotonic()
        gole_feito = False
        while True:
            app.ult_msg = time.time()                # garrafa "online"
            if not gole_feito and time.monotonic() - t0 >= 120:
                app.evento_simulado("gole", SIM_GOLE_ML)
                gole_feito = True
                print(f"[simulação] gole de {SIM_GOLE_ML} ml")
            time.sleep(1)
    threading.Thread(target=roda, daemon=True).start()


def inicia_replay(app, arquivo, velocidade):
    def roda():
        with open(arquivo, newline="", encoding="utf-8") as f:
            linhas = list(csv.DictReader(f))
        print(f"[replay] {len(linhas)} leituras de {arquivo} a {velocidade}x")
        app.mqtt_ok = True
        ant = None
        atraso = 0.0          # dorme em blocos: a 43 leituras/s, um sleep por leitura atrasaria o replay
        for r in linhas:
            s = valida(r)
            if s is None:
                app.descartadas += 1
                continue
            if ant is not None and s["t_ms"] is not None:
                atraso += max(0.0, min(2.0, (s["t_ms"] - ant) / 1000)) / velocidade
            else:
                atraso += 0.25 / velocidade
            ant = s["t_ms"]
            if atraso >= 0.05:
                time.sleep(atraso)
                atraso = 0.0
            app.processa([s])
        print("[replay] fim do arquivo")
        app.mqtt_ok = False
    threading.Thread(target=roda, daemon=True).start()


# -------------------------------- HTTP --------------------------------
def ip_local():
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("10.255.255.255", 1))     # não envia nada; só descobre a interface de saída
        ip = s.getsockname()[0]
        s.close()
        return ip
    except OSError:
        return None


class Handler(BaseHTTPRequestHandler):
    app = None
    porta = HTTP_PORTA
    server_version = "SmartBottle"
    sys_version = ""

    def log_message(self, fmt, *args):     # silencia o log de cada requisição
        pass

    def _host_ok(self):
        """Bloqueia DNS rebinding: só aceita Host = localhost ou um IP literal, na nossa porta."""
        host = (self.headers.get("Host") or "").strip()
        nome, _, porta = host.rpartition(":")
        if porta != str(self.porta):
            return False
        nome = nome.strip("[]")
        if nome == "localhost":
            return True
        try:
            ipaddress.ip_address(nome)
            return True
        except ValueError:
            return False

    def _envia(self, codigo, corpo, tipo="application/json; charset=utf-8"):
        if isinstance(corpo, (dict, list)):
            corpo = json.dumps(corpo, ensure_ascii=False).encode()
        self.send_response(codigo)
        self.send_header("Content-Type", tipo)
        self.send_header("Content-Length", str(len(corpo)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Content-Security-Policy",
                         "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
                         "connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'")
        self.end_headers()
        self.wfile.write(corpo)

    def do_GET(self):
        if not self._host_ok():
            return self._envia(403, {"erro": "host não permitido"})
        caminho, _, consulta = self.path.partition("?")
        if caminho == "/api/estado":
            return self._envia(200, self.app.estado())
        if caminho == "/api/dia":
            # a data vem do usuário: só aceita AAAA-MM-DD exato, dentro dos últimos DIA_MAX_ATRAS dias
            try:
                valores = urllib.parse.parse_qs(consulta, max_num_fields=4).get("d", [])
                if len(valores) != 1 or len(valores[0]) != 10:
                    raise ValueError
                d = datetime.strptime(valores[0], "%Y-%m-%d").date()
            except ValueError:
                return self._envia(400, {"erro": "use ?d=AAAA-MM-DD"})
            hoje = datetime.now().date()
            if not hoje - timedelta(days=DIA_MAX_ATRAS) <= d <= hoje:
                return self._envia(404, {"erro": f"só os últimos {DIA_MAX_ATRAS} dias"})
            return self._envia(200, self.app.dia(d))
        if caminho in ESTATICOS:
            nome, tipo = ESTATICOS[caminho]
            with open(os.path.join(PASTA, nome), "rb") as f:
                return self._envia(200, f.read(), tipo)
        self._envia(404, {"erro": "não encontrado"})

    def do_POST(self):
        if not self._host_ok():
            return self._envia(403, {"erro": "host não permitido"})
        # Anti-CSRF: exige JSON (força preflight CORS, que este servidor não autoriza)
        # e, se o navegador mandar Origin, ele tem que ser esta própria página.
        if (self.headers.get("Content-Type") or "").split(";")[0].strip() != "application/json":
            return self._envia(415, {"erro": "use application/json"})
        origem = self.headers.get("Origin")
        if origem and origem != "http://" + self.headers.get("Host", ""):
            return self._envia(403, {"erro": "origem não permitida"})
        try:
            n = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            n = -1
        if not 0 <= n <= 1024:
            return self._envia(413, {"erro": "corpo inválido"})
        try:
            dados = json.loads(self.rfile.read(n) or b"{}")
        except ValueError:
            return self._envia(400, {"erro": "JSON inválido"})

        if self.path == "/api/meta":
            ml = dados.get("meta_ml") if isinstance(dados, dict) else None
            if isinstance(ml, bool) or not isinstance(ml, int) or not 500 <= ml <= 5000:
                return self._envia(400, {"erro": "meta deve ser um inteiro entre 500 e 5000 ml"})
            self.app.define_meta(ml)
            return self._envia(200, {"ok": True, "meta_ml": ml})
        if self.path == "/api/descarte":
            ml = dados.get("ml") if isinstance(dados, dict) else None
            # json.loads aceita NaN e Infinity: isfinite barra os dois
            if isinstance(ml, bool) or not isinstance(ml, (int, float)) or not math.isfinite(ml) \
                    or not 1 <= ml <= 2000:
                return self._envia(400, {"erro": "informe um valor entre 1 e 2000 ml"})
            r = self.app.registra_descarte(round(float(ml), 1))
            if r is None:
                return self._envia(409, {"erro": "não há goles registrados hoje para corrigir"})
            return self._envia(200, {"ok": True, **r})
        if self.path == "/api/descarte/desfazer":
            did = dados.get("id") if isinstance(dados, dict) else None
            if isinstance(did, bool) or not isinstance(did, int):
                return self._envia(400, {"erro": "id inválido"})
            if self.app.desfaz_descarte(did):
                return self._envia(200, {"ok": True})
            return self._envia(404, {"erro": f"registro não encontrado ou com mais de {PRAZO_DESFAZER_H} h"})
        if self.path == "/api/evento/resolver":
            eid = dados.get("id") if isinstance(dados, dict) else None
            como = dados.get("como") if isinstance(dados, dict) else None
            if isinstance(eid, bool) or not isinstance(eid, int) or como not in ("gole", "descarte"):
                return self._envia(400, {"erro": "pedido inválido"})
            erro = self.app.resolve_evento(eid, como)
            if erro:
                return self._envia(409, {"erro": erro})
            return self._envia(200, {"ok": True})
        if self.path == "/api/simulacao/nivel":
            if self.app.modo != "simulação":          # só existe no modo --simular
                return self._envia(404, {"erro": "não encontrado"})
            ml = dados.get("ml") if isinstance(dados, dict) else None
            if isinstance(ml, bool) or not isinstance(ml, int) or not 0 <= ml <= SIM_NIVEL_MAX_ML:
                return self._envia(400, {"erro": f"nível deve ser um inteiro entre 0 e {SIM_NIVEL_MAX_ML} ml"})
            self.app.define_sim_nivel(ml, registrar=True)
            return self._envia(200, {"ok": True, "ml": ml})
        if self.path == "/api/tara":
            if self.app.tara():
                return self._envia(200, {"ok": True})
            return self._envia(409, {"erro": "a garrafa precisa estar vazia e parada na base"})
        self._envia(404, {"erro": "não encontrado"})


def main():
    p = argparse.ArgumentParser(description="Smart Bottle - app web local")
    p.add_argument("--replay", metavar="CSV", help="reproduz um CSV gravado em vez de ouvir o broker")
    p.add_argument("--velocidade", type=float, default=1.0, help="velocidade do replay (ex.: 10)")
    p.add_argument("--lan", action="store_true", help="libera acesso de outros aparelhos da rede")
    p.add_argument("--teste", action="store_true",
                   help="ao vivo, mas começando do zero num banco de teste (não mexe no histórico real)")
    p.add_argument("--simular", action="store_true",
                   help="sem garrafa: histórico e goles sintéticos para testar os avisos")
    p.add_argument("--porta", type=int, default=HTTP_PORTA)
    p.add_argument("--alerta-min", type=int, default=ALERTA_SEM_BEBER_MIN, metavar="MIN",
                   help=f"minutos sem beber até avisar (padrão {ALERTA_SEM_BEBER_MIN}; use 1 ou 2 para testar)")
    a = p.parse_args()
    if not 1 <= a.alerta_min <= 600:
        p.error("--alerta-min deve ficar entre 1 e 600")
    opc = {"alerta_min": a.alerta_min, "ntfy": topico_ntfy()}

    if not (a.simular or a.replay):      # modo ao vivo/teste exige o tópico antes de criar qualquer arquivo
        exige_topico()
    os.makedirs(PASTA_DADOS, exist_ok=True)
    carimbo = datetime.now().strftime("%Y%m%d_%H%M%S")
    if a.simular:
        db = os.path.join(PASTA_DADOS, "simulacao.db")
        for sufixo in ("", "-wal", "-shm"):            # simulação sempre começa do zero
            if os.path.exists(db + sufixo):
                os.remove(db + sufixo)
        app = App("simulação", db, **opc)
        inicia_simulacao(app)
    elif a.replay:
        db = os.path.join(PASTA_DADOS, "replay.db")
        for sufixo in ("", "-wal", "-shm"):            # replay sempre começa do zero
            if os.path.exists(db + sufixo):
                os.remove(db + sufixo)
        app = App("replay", db, **opc)
        inicia_replay(app, a.replay, max(0.1, a.velocidade))
    elif a.teste:
        # banco de teste novo a cada execução; leva a tara e a meta do banco real, se existirem
        real = os.path.join(PASTA_DADOS, "smartbottle.db")
        db = os.path.join(PASTA_DADOS, "teste.db")
        for sufixo in ("", "-wal", "-shm"):
            if os.path.exists(db + sufixo):
                os.remove(db + sufixo)
        app = App("ao vivo", db, os.path.join(PASTA_DADOS, f"leituras_teste_{carimbo}.csv"), **opc)
        if os.path.exists(real):
            origem = sqlite3.connect(real)
            try:
                for chave, valor in origem.execute("SELECT chave, valor FROM config"):
                    app._set_cfg(chave, valor)
            except sqlite3.Error:
                pass
            origem.close()
            app.meta = int(app._cfg("meta_ml", META_PADRAO_ML))
            app.det.tara_raw = float(app._cfg("tara_raw", det.TARA_RAW))
        print("[teste] começando do zero em dados/teste.db (o histórico real não é alterado)")
        inicia_mqtt(app)
    else:
        app = App("ao vivo", os.path.join(PASTA_DADOS, "smartbottle.db"),
                  os.path.join(PASTA_DADOS, f"leituras_{carimbo}.csv"), **opc)
        inicia_mqtt(app)

    inicia_alertas(app)
    host = "0.0.0.0" if a.lan else HTTP_HOST
    Handler.app, Handler.porta = app, a.porta
    srv = ThreadingHTTPServer((host, a.porta), Handler)
    print(f"\nSmart Bottle ({app.modo}{', teste' if a.teste and app.modo == 'ao vivo' else ''}) rodando.")
    print(f"  Neste computador:  http://127.0.0.1:{a.porta}")
    if host != "127.0.0.1":
        ip = ip_local()
        print(f"  Na mesma rede:     http://{ip or '<IP-deste-computador>'}:{a.porta}"
              "   (acessível por qualquer aparelho da rede)")
    print(f"  Avisos: sem beber após {app.alerta_min} min; envio pelo ntfy "
          f"{'LIGADO' if app.ntfy else 'desligado'}.")
    print("Ctrl+C para parar.\n")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        if app.csv_f:
            app.csv_f.close()
        print("\nEncerrado.")


if __name__ == "__main__":
    main()
