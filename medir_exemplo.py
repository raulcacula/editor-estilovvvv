"""Mede os efeitos de um vídeo de exemplo e salva um perfil em JSON.

Mede: cortes, flashes (instante e intensidade), curva de zoom após cada corte,
amplitude de shake após cada corte e diferença média de cor (LAB) em relação ao bruto.
Itens que não puderem ser medidos com confiança ficam como null, nunca inventados.

Uso:
    python medir_exemplo.py exemplo.mp4 --saida perfil_exemplo.json [--bruto usuario.mp4]
"""
import argparse
import json
import sys

import cv2
import numpy as np

LARGURA = 320
JANELA_EFEITO = 0.4      # segundos observados após cada corte
PASSO_CURVA = 0.05       # resolução da curva de zoom e shake
LIMITE_FLASH = 20        # salto de brilho médio (0-255) que conta como flash
MAX_QUADROS_FLASH = 3


def ler(caminho):
    cap = cv2.VideoCapture(caminho)
    if not cap.isOpened():
        raise SystemExit(f"Não consegui abrir {caminho}")
    fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
    cinzas, labs = [], []
    while True:
        ok, f = cap.read()
        if not ok:
            break
        h, w = f.shape[:2]
        p = cv2.resize(f, (LARGURA, max(2, int(h * LARGURA / w))))
        cinzas.append(cv2.cvtColor(p, cv2.COLOR_BGR2GRAY))
        if len(cinzas) % 5 == 1:
            labs.append(cv2.cvtColor(p, cv2.COLOR_BGR2LAB).reshape(-1, 3).mean(axis=0))
    cap.release()
    if len(cinzas) < 3:
        raise SystemExit(f"Vídeo sem quadros suficientes: {caminho}")
    return fps, cinzas, np.mean(labs, axis=0)


def achar_cortes(cinzas, fps):
    """Corte = pico local da diferença entre quadros, bem acima da mediana.

    Usa a mediana (robusta a flashes e a poucos cortes), não média + desvio.
    """
    pq = [cv2.resize(c, (160, 90)).astype(np.float32) for c in cinzas]
    d = np.array([np.abs(pq[i] - pq[i - 1]).mean() for i in range(1, len(pq))])
    limite = max(4.0 * np.median(d), 3.0)
    janela = max(2, int(0.1 * fps))
    cortes = [0]
    for i, v in enumerate(d, 1):
        vizinhos = d[max(0, i - 1 - janela):i - 1 + janela + 1]
        if v < limite or v < vizinhos.max():
            continue
        if (i - cortes[-1]) / fps >= 0.2:
            cortes.append(i)
    return cortes


def flashes(cinzas, fps):
    brilho = np.array([c.mean() for c in cinzas])
    saltos = np.diff(brilho)
    eventos = []
    i = 0
    while i < len(saltos):
        if saltos[i] > LIMITE_FLASH:
            fim = i
            while fim + 1 < len(saltos) and saltos[fim + 1] > 0 and (fim + 1 - i) < MAX_QUADROS_FLASH:
                fim += 1
            pico = float(brilho[i + 1:fim + 2].max() - np.median(brilho))
            eventos.append({"instante": round((i + 1) / fps, 3), "intensidade": round(pico, 1)})
            i = fim + 1
        else:
            i += 1
    return eventos


def escala_entre(a, b):
    orb = cv2.ORB_create(400)
    ka, da = orb.detectAndCompute(a, None)
    kb, db = orb.detectAndCompute(b, None)
    if da is None or db is None or len(ka) < 12 or len(kb) < 12:
        return None
    m = cv2.BFMatcher(cv2.NORM_HAMMING, crossCheck=True).match(da, db)
    if len(m) < 12:
        return None
    p1 = np.float32([ka[x.queryIdx].pt for x in m])
    p2 = np.float32([kb[x.trainIdx].pt for x in m])
    M, _ = cv2.estimateAffinePartial2D(p1, p2)
    if M is None:
        return None
    return float(np.hypot(M[0, 0], M[1, 0])), float(M[0, 2]), float(M[1, 2])


def medir_corte(cinzas, inicio, fps):
    n_pass = int(JANELA_EFEITO / PASSO_CURVA)
    passos_quadro = max(1, int(round(PASSO_CURVA * fps)))
    escala_acum = 1.0
    curva, desloc_x, desloc_y = [], [], []
    for k in range(n_pass + 1):
        idx = inicio + k * passos_quadro
        if idx >= len(cinzas):
            break
        if k > 0:
            r = escala_entre(cinzas[idx - passos_quadro], cinzas[idx])
            if r is not None:
                escala_acum *= r[0]
            desloc_x.append(r[1] if r else 0.0)
            desloc_y.append(r[2] if r else 0.0)
        curva.append({"t": round(k * PASSO_CURVA, 2), "escala": round(escala_acum, 4)})
    return curva, desloc_x, desloc_y


def shake(desloc_x, desloc_y, largura):
    if len(desloc_x) < 4:
        return None
    x, y = np.array(desloc_x), np.array(desloc_y)
    kernel = np.ones(5) / 5
    sx = np.convolve(np.pad(np.cumsum(x), 2, mode="edge"), kernel, mode="valid")
    sy = np.convolve(np.pad(np.cumsum(y), 2, mode="edge"), kernel, mode="valid")
    residuo = np.hypot(np.cumsum(x) - sx, np.cumsum(y) - sy)
    return round(float(residuo.max()) / largura * 100, 3)


def main():
    p = argparse.ArgumentParser(description="Mede efeitos de um vídeo de exemplo")
    p.add_argument("exemplo")
    p.add_argument("--saida", default="perfil_exemplo.json")
    p.add_argument("--bruto", default=None, help="Opcional: vídeo sem efeito, para medir a cor relativa")
    args = p.parse_args()

    fps, cin, lab_e = ler(args.exemplo)
    cortes = achar_cortes(cin, fps)
    tempos_corte = [c / fps for c in cortes]
    fins = cortes[1:] + [len(cin)]
    duracoes = [(b - a) / fps for a, b in zip(cortes, fins)]

    por_corte = []
    for c_idx, inicio in enumerate(cortes):
        curva, dx, dy = medir_corte(cin, inicio, fps)
        por_corte.append({
            "corte": c_idx + 1,
            "instante": round(tempos_corte[c_idx], 3),
            "curva_zoom": curva,
            "shake_pct": shake(dx, dy, LARGURA),
        })

    fl = flashes(cin, fps)
    for ev in fl:
        anteriores = [t for t in tempos_corte if t <= ev["instante"]]
        ev["apos_corte_s"] = round(ev["instante"] - anteriores[-1], 3) if anteriores else None

    cor = None
    if args.bruto:
        _, _, lab_b = ler(args.bruto)
        cor = {"diferenca_lab": np.round(lab_e - lab_b, 2).tolist()}

    perfil = {
        "fps": fps,
        "duracao": round(len(cin) / fps, 2),
        "cortes": [round(t, 3) for t in tempos_corte],
        "duracao_media_plano": round(float(np.mean(duracoes)), 3),
        "flashes": fl,
        "efeitos_por_corte": por_corte,
        "cor": cor,
    }
    with open(args.saida, "w", encoding="utf-8") as f:
        json.dump(perfil, f, indent=2, ensure_ascii=False)

    print(f"Cortes: {len(cortes)} | duração média do plano: {perfil['duracao_media_plano']} s")
    print(f"Flashes: {len(fl)}")
    for ev in fl:
        print(f"  {ev['instante']}s  intensidade {ev['intensidade']}  ({ev['apos_corte_s']} s após o corte)")
    print(f"PRONTO: {args.saida} criado")


if __name__ == "__main__":
    try:
        main()
    except SystemExit:
        raise
    except Exception as erro:
        print(f"ERRO ao medir exemplo: {erro}", file=sys.stderr)
        sys.exit(1)
