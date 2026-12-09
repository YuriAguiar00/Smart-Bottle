"""
logger_v2.py - grava as leituras da Smart Bottle em CSV, com rótulos.

Diferenças em relação ao logger.py:
  * entende o firmware novo (50 Hz, várias leituras por mensagem) E o antigo (1 leitura por mensagem);
  * só aceita rótulos válidos e avisa na hora se você digitar errado;
  * atalhos por número (digite ? para ver a lista);
  * conta mensagens perdidas.
O CSV tem as mesmas colunas do logger.py (+ a coluna seq no fim), então as análises continuam valendo.

Uso:  py logger_v2.py nome_da_coleta
"""
import csv
import json
import os
import re
import sys
import threading
import time
from datetime import datetime

import paho.mqtt.client as mqtt

BROKER = "broker.hivemq.com"
PORT = 1883
# Tópico vem da variável de ambiente SMARTBOTTLE_TOPICO (igual ao MQTT_TOPIC do firmware).
TOPIC = os.environ.get("SMARTBOTTLE_TOPICO", "").strip()
if len(TOPIC) < 16 or any(c in TOPIC for c in "#+$") or "CHANGE_ME" in TOPIC:
    sys.exit("Defina a variável de ambiente SMARTBOTTLE_TOPICO com um tópico longo e aleatório (mín. 16 caracteres, sem # + $), IGUAL ao MQTT_TOPIC do firmware (secrets.h). Veja o LEIAME.")

GYRO_DPS_POR_LSB = 0.061      # mesmas conversões do firmware antigo
ACCEL_LSB_POR_G = 16384.0

ATALHOS = {
    "0": "pausa", "1": "gole", "2": "gole_longo", "3": "descarte", "4": "descarte_completo",
    "5": "reabastece", "6": "pega_sem_beber", "7": "inclina_sem_beber", "8": "mao_apoiada", "9": "erro",
}
VALIDOS = set(ATALHOS.values()) | {"garrafa_vazia", "ruido", "objeto_na_base", "gira_base", "servir_copo"}
PADRAO_CAL = re.compile(r"^cal_\d+$")

nome = sys.argv[1] if len(sys.argv) > 1 else "experimento"
arquivo = f"{nome}_{datetime.now():%Y%m%d_%H%M%S}.csv"
CAMPOS = ["t_pc", "t_ms", "peso_raw", "gx", "gy", "gz", "ax", "ay", "az", "rotulo", "seq"]

rotulo = ""
lock = threading.Lock()
linhas = 0
mensagens = 0
perdidas = 0
ultimo_seq = None

f = open(arquivo, "w", newline="", encoding="utf-8")
writer = csv.DictWriter(f, fieldnames=CAMPOS)
writer.writeheader()


def ajuda():
    print("\nRótulos (digite o nome ou o número + Enter):")
    for k, v in ATALHOS.items():
        print(f"   {k} = {v}")
    print("   também: garrafa_vazia, cal_200 (cal_ + número), ruido, objeto_na_base, gira_base, servir_copo")
    print("   ? = mostra esta lista\n")


def on_connect(client, userdata, flags, rc, properties=None):
    print("Conectado ao broker. Gravando em:", arquivo)
    client.subscribe(TOPIC)


def on_message(client, userdata, msg):
    global linhas, mensagens, perdidas, ultimo_seq
    try:
        d = json.loads(msg.payload)
    except ValueError:
        return
    agora = time.time()
    novas = []
    if isinstance(d, dict) and d.get("v") == 2 and isinstance(d.get("s"), list):
        # formato novo: várias leituras cruas
        try:
            t0, dt, p, seq = int(d["t"]), int(d["dt"]), int(d["p"]), int(d["seq"])
            for i, s in enumerate(d["s"]):
                gx, gy, gz, ax, ay, az = (int(v) for v in s)
                novas.append({
                    "t_ms": t0 + i * dt, "peso_raw": p,
                    "gx": round(gx * GYRO_DPS_POR_LSB, 2), "gy": round(gy * GYRO_DPS_POR_LSB, 2),
                    "gz": round(gz * GYRO_DPS_POR_LSB, 2),
                    "ax": round(ax / ACCEL_LSB_POR_G, 3), "ay": round(ay / ACCEL_LSB_POR_G, 3),
                    "az": round(az / ACCEL_LSB_POR_G, 3), "seq": seq,
                })
        except (KeyError, TypeError, ValueError):
            return
    elif isinstance(d, dict) and "peso_raw" in d:
        # formato antigo: 1 leitura por mensagem
        seq = None
        novas.append({k: d.get(k, "") for k in CAMPOS if k not in ("t_pc", "rotulo", "seq")})
    else:
        return

    with lock:
        if seq is not None:
            if ultimo_seq is not None and seq > ultimo_seq + 1:
                perdidas += seq - ultimo_seq - 1
            ultimo_seq = seq
        for i, r in enumerate(novas):
            r["t_pc"] = round(agora - (len(novas) - 1 - i) * 0.02, 3) if seq is not None else agora
            r["rotulo"] = rotulo
            r.setdefault("seq", "")
            writer.writerow(r)
        f.flush()
        linhas += len(novas)
        mensagens += 1
        mostrar = (seq is None) or (mensagens % 5 == 0)   # ~2 linhas por segundo no formato novo
        rot = rotulo
    if mostrar:
        u = novas[-1]
        extra = f"  perdidas={perdidas}" if seq is not None else ""
        print(f"[{linhas}] peso_raw={u['peso_raw']}  az={u['az']}  rotulo='{rot}'{extra}")


def ler_rotulos():
    global rotulo
    for linha in sys.stdin:
        txt = linha.strip().lower()
        if txt == "?":
            ajuda()
            continue
        txt = ATALHOS.get(txt, txt)
        if txt in VALIDOS or PADRAO_CAL.match(txt):
            with lock:
                rotulo = txt
            print(f">>> rotulo agora: '{rotulo}'")
        else:
            print(f"!!! RÓTULO INVÁLIDO: '{linha.strip()}'  (continua '{rotulo}'). Digite ? para ver a lista.")


try:
    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2)
except AttributeError:      # paho-mqtt 1.x
    client = mqtt.Client()
client.on_connect = on_connect
client.on_message = on_message
client.connect(BROKER, PORT, 60)

ajuda()
threading.Thread(target=ler_rotulos, daemon=True).start()
print("Digite um rótulo + Enter a qualquer momento. Ctrl+C para parar.")
try:
    client.loop_forever()
except KeyboardInterrupt:
    pass
finally:
    f.close()
    print(f"\nFim. {linhas} leituras ({mensagens} mensagens) salvas em {arquivo}. Mensagens perdidas: {perdidas}")
