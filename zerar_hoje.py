"""
Apaga os eventos, os descartes e os avisos registrados HOJE no app (dados/smartbottle.db).
Mantém a tara, a meta e os dias anteriores.

Uso (com o app PARADO):   py zerar_hoje.py
"""
import os
import sqlite3
import sys
from datetime import date

db = os.path.join(os.path.dirname(os.path.abspath(__file__)), "dados", "smartbottle.db")
if not os.path.exists(db):
    sys.exit("Não achei dados/smartbottle.db: o app ainda não rodou ao vivo nesta pasta.")

hoje = date.today().isoformat()
con = sqlite3.connect(db)
n_ev = con.execute("SELECT COUNT(*) FROM eventos WHERE ts >= ?", (hoje,)).fetchone()[0]
n_desc = con.execute("SELECT COUNT(*) FROM descartes WHERE ts >= ?", (hoje,)).fetchone()[0]
print(f"Hoje ({hoje}): {n_ev} eventos e {n_desc} descartes registrados.")
if n_ev == 0 and n_desc == 0:
    sys.exit("Nada para apagar.")
if input("Apagar tudo de hoje? Digite SIM para confirmar: ").strip().upper() != "SIM":
    sys.exit("Cancelado, nada foi apagado.")

with con:   # tudo ou nada
    con.execute("DELETE FROM ajustes WHERE descarte_id IN (SELECT id FROM descartes WHERE ts >= ?)", (hoje,))
    con.execute("DELETE FROM ajustes WHERE evento_id IN (SELECT id FROM eventos WHERE ts >= ?)", (hoje,))
    con.execute("DELETE FROM descartes WHERE ts >= ?", (hoje,))
    con.execute("DELETE FROM eventos WHERE ts >= ?", (hoje,))
    tem_avisos = con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='notificacoes'").fetchone()
    if tem_avisos:   # sem isso, "perto da meta" e "média" de hoje não seriam avisados de novo
        con.execute("DELETE FROM notificacoes WHERE ts >= ?", (hoje,))
con.close()
print("Pronto: o dia de hoje foi zerado. A tara e a meta continuam salvas.")
