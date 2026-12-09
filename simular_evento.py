"""
Insere um evento falso no banco de SIMULAÇÃO ou de TESTE, para ver o app sem a garrafa.
Pode rodar com o app aberto: a página mostra o evento na próxima atualização (2 s).

    py simular_evento.py gole 150              -> dados/simulacao.db (app rodando com --simular)
    py simular_evento.py descarte 320
    py simular_evento.py incerto 120
    py simular_evento.py reabastece 500        -> põe 500 ml na garrafa
    py simular_evento.py nivel 800             -> só ajusta a água na garrafa (sem evento)
    py simular_evento.py descarte 320 --teste  -> dados/teste.db (app rodando com --teste)

Na simulação, gole, descarte e incerto tiram a água da garrafa e reabastece põe; sem água
suficiente, o evento fica limitado ao que havia. No --teste (garrafa real) o nível vem do sensor
e não é mexido.

Nunca escreve no histórico real (dados/smartbottle.db).
"""
import argparse
import os
import sqlite3
import sys
from datetime import datetime

PASTA_DADOS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "dados")

p = argparse.ArgumentParser(description="Insere um evento falso no banco de simulação/teste")
p.add_argument("tipo", choices=["gole", "descarte", "incerto", "reabastece", "nivel"])
p.add_argument("ml", type=int, help="ml do evento (1 a 2000); para nivel, 0 a 2000")
p.add_argument("--teste", action="store_true", help="usa dados/teste.db em vez de dados/simulacao.db")
a = p.parse_args()
if not (0 if a.tipo == "nivel" else 1) <= a.ml <= 2000:
    sys.exit("ml fora da faixa (1 a 2000; para nivel, 0 a 2000)")
if a.tipo in ("nivel", "reabastece") and a.teste:
    sys.exit("No --teste o nível vem do sensor da garrafa real: use só gole, descarte ou incerto.")

db = os.path.join(PASTA_DADOS, "teste.db" if a.teste else "simulacao.db")
if not os.path.exists(db):
    sys.exit(f"Não achei {db}. Rode antes o app com {'--teste' if a.teste else '--simular'}.")

con = sqlite3.connect(db, timeout=5)
try:
    tem = con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='eventos'").fetchone()
    if not tem:
        sys.exit("O banco ainda não tem a tabela de eventos: abra o app uma vez antes.")
    simulacao = not a.teste

    def nivel_atual():
        r = con.execute("SELECT valor FROM config WHERE chave = 'sim_nivel_ml'").fetchone()
        try:
            return float(r[0]) if r else 750.0
        except ValueError:
            return 750.0

    def grava_nivel(ml):
        con.execute("INSERT OR REPLACE INTO config VALUES ('sim_nivel_ml', ?)", (str(round(max(0.0, min(2000.0, ml)), 1)),))

    if a.tipo == "nivel":
        with con:
            grava_nivel(a.ml)
        print(f"Nível da garrafa simulada: {a.ml} ml.")
        sys.exit(0)

    ml = float(a.ml)
    if simulacao and a.tipo != "reabastece":
        nivel = nivel_atual()
        if nivel < 1:
            sys.exit("A garrafa simulada está vazia: use  reabastece <ml>  ou  nivel <ml>  antes.")
        if ml > nivel:
            print(f"Só havia {nivel:.0f} ml na garrafa: o evento ficou com {nivel:.0f} ml.")
            ml = nivel
    if a.tipo == "reabastece":
        antes = nivel_atual()
        ts = datetime.now().isoformat(timespec="seconds")
        with con:
            con.execute(
                "INSERT INTO eventos (ts, tipo, saiu_g, peso_antes, peso_depois, incl_max, t_incl60, contado,"
                " t30_80, zona, sugestao, tipo_sensor) VALUES (?, 'reabastecimento', ?, ?, ?, 15, 0, 0, NULL, 0, NULL,"
                " 'reabastecimento')", (ts, -ml, antes, antes + ml))
            grava_nivel(antes + ml)
        print(f"Reabastecido com {a.ml} ml às {ts[11:16]}: a garrafa tem {min(2000, antes + ml):.0f} ml.")
        sys.exit(0)

    # medidas coerentes com a regra do detector.py, para o evento parecer real na lista
    a.ml = ml
    if a.tipo == "descarte":      # saiu tudo, virou rápido
        antes, depois, t3080, incl = float(a.ml), 0.0, 0.45, 128.0
    elif a.tipo == "gole":        # saiu ~30% da água, virou devagar
        antes, depois, t3080, incl = a.ml / 0.3, a.ml / 0.3 - a.ml, 1.1, 95.0
    else:                         # zona difícil, tempo entre 0,70 e 0,80 s
        antes, depois, t3080, incl = float(a.ml), 0.0, 0.75, 120.0
    if simulacao:                 # peso antes/depois de verdade, a partir do nível simulado
        antes, depois = nivel, nivel - ml
    zona = int(a.tipo == "incerto")
    ts = datetime.now().isoformat(timespec="seconds")
    with con:
        con.execute(
            "INSERT INTO eventos (ts, tipo, saiu_g, peso_antes, peso_depois, incl_max, t_incl60, contado,"
            " t30_80, zona, sugestao, tipo_sensor) VALUES (?, ?, ?, ?, ?, ?, 0.8, ?, ?, ?, NULL, ?)",
            (ts, a.tipo, float(a.ml), round(antes, 1), round(depois, 1), incl,
             int(a.tipo == "gole"), t3080, zona, a.tipo))
        if simulacao:
            grava_nivel(nivel_atual() - ml)
finally:
    con.close()
print(f"{a.tipo} de {a.ml:.0f} ml inserido às {ts[11:16]} em {os.path.basename(db)}.")
