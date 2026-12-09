"""
calibrar.py - calcula o fator de calibração da Smart Bottle a partir do CSV do logger.

Uso:
    py calibrar.py calibracao_XXXX.csv

Rótulos esperados no CSV (digitados no logger.py durante a calibração):
    garrafa_vazia (ou cal_0) -> garrafa vazia na base (vira a tara, 0 g)
    cal_200   -> depois de colocar 200 ml (200 g) de água
    cal_400, cal_600, cal_800 ...
O número no rótulo é o total de gramas de água na garrafa naquele degrau.

Só usa bibliotecas que já vêm com o Python (não precisa instalar nada).
"""
import csv
import re
import statistics
import sys

COLUNA_PESO = "peso_raw"
COLUNA_ROTULO = "rotulo"
CORTE = 0.2  # descarta 20% do início e do fim de cada degrau (mão encostando, água balançando)


def ler_degraus(caminho):
    degraus = {}
    with open(caminho, newline="", encoding="utf-8") as f:
        leitor = csv.DictReader(f)
        if COLUNA_PESO not in leitor.fieldnames or COLUNA_ROTULO not in leitor.fieldnames:
            sys.exit(f"O CSV precisa das colunas '{COLUNA_PESO}' e '{COLUNA_ROTULO}'. "
                     f"Colunas encontradas: {leitor.fieldnames}")
        for linha in leitor:
            rot = (linha[COLUNA_ROTULO] or "").strip().lower()
            if rot == "garrafa_vazia":  # rótulo usado na coleta da v2 para o degrau 0 g
                rot = "cal_0"
            m = re.match(r"^cal_?(\d+)$", rot)
            if not m:
                continue
            try:
                valor = float(linha[COLUNA_PESO])
            except ValueError:
                continue
            degraus.setdefault(int(m.group(1)), []).append(valor)
    return degraus


def main():
    if len(sys.argv) < 2:
        sys.exit("Uso: py calibrar.py arquivo.csv")
    degraus = ler_degraus(sys.argv[1])
    if len(degraus) < 3:
        sys.exit(f"Achei só {len(degraus)} degraus (cal_0, cal_200...). São necessários pelo menos 3.")

    gramas, medianas, desvios = [], [], []
    for g in sorted(degraus):
        v = degraus[g]
        n = len(v)
        miolo = v[int(n * CORTE): n - int(n * CORTE)] or v
        gramas.append(g)
        medianas.append(statistics.median(miolo))
        desvios.append(statistics.pstdev(miolo))

    # Reta: peso_raw = tara + fator * gramas (mínimos quadrados)
    mg, mr = statistics.fmean(gramas), statistics.fmean(medianas)
    fator = sum((g - mg) * (r - mr) for g, r in zip(gramas, medianas)) / \
        sum((g - mg) ** 2 for g in gramas)
    tara = mr - fator * mg

    print("\n=== Degraus ===")
    print(f"{'água (g)':>9} {'amostras':>9} {'mediana raw':>13} {'medido (g)':>11} {'erro (g)':>9} {'oscil. (g)':>11}")
    erros = []
    for g, r, d in zip(gramas, medianas, desvios):
        medido = (r - tara) / fator
        erro = medido - g
        erros.append(abs(erro))
        print(f"{g:>9} {len(degraus[g]):>9} {r:>13.0f} {medido:>11.1f} {erro:>+9.1f} {d / abs(fator):>11.2f}")

    print("\n=== Resultado ===")
    print(f"Fator de calibração: {fator:.1f} contagens por grama"
          + ("  (negativo = célula montada invertida, normal na nossa base)" if fator < 0 else ""))
    print(f"Tara (garrafa vazia): {tara:.0f}")
    print(f"Maior erro: {max(erros):.1f} g   (meta do projeto: até 10 g)")
    print(f"\nFórmula:  gramas = (peso_raw - ({tara:.0f})) / ({fator:.1f})")
    print("Anote esses dois números: eles valem só para ESTA montagem.\n")


if __name__ == "__main__":
    main()
