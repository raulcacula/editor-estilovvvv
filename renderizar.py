"""Aplica um plano de efeitos em um clipe já cortado e exporta o vídeo final.

O clipe do usuário já está cortado e sincronizado com a música: o renderizador
NÃO recorta nem reordena. Só aplica efeitos nos instantes indicados pelo plano.

Uso:
    python renderizar.py clipe.mp4 plano.json --saida final.mp4 --qualidade 4k
    python renderizar.py clipe.mp4 plano.json --saida final.mp4 --qualidade 720p
"""
import argparse
import json
import os
import subprocess
import sys
import tempfile

import cv2
import numpy as np

TIPOS = {"zoom", "shake", "flash", "motion_blur", "cor"}
ALVO_LADO_MAIOR = {"4k": 3840, "720p": 1280}
ALVO_LADO_MENOR = {"4k": 2160, "720p": 720}
BITRATE = {"4k": "40M", "720p": "8M"}


def validar(plano, duracao_clipe):
    erros = []
    efeitos = plano.get("efeitos", [])
    for k, e in enumerate(efeitos):
        if e.get("tipo") not in TIPOS:
            erros.append(f"efeito {k}: tipo inválido '{e.get('tipo')}'")
        ini, dur = e.get("inicio"), e.get("duracao")
        if not isinstance(ini, (int, float)) or not isinstance(dur, (int, float)):
            erros.append(f"efeito {k}: início ou duração não numéricos")
            continue
        if dur <= 0:
            erros.append(f"efeito {k}: duração deve ser maior que zero")
        if ini < 0 or ini + dur > duracao_clipe + 0.1:
            erros.append(f"efeito {k}: fora do clipe ({ini:.2f}s + {dur:.2f}s)")
        inten = e.get("intensidade")
        if not isinstance(inten, (int, float)) or not (0 <= inten <= 1):
            erros.append(f"efeito {k}: intensidade deve estar entre 0 e 1")
    return erros


def efeito_ativo(efeitos, t):
    """Retorna os efeitos ativos em t, com o fator de decaimento (1 no início, 0 no fim)."""
    ativos = []
    for e in efeitos:
        dt = t - e["inicio"]
        if 0 <= dt < e["duracao"]:
            ativos.append((e, 1 - dt / e["duracao"], dt))
    return ativos


def aplicar(frame, ativos, largura_base):
    out = frame.astype(np.float32)
    h, w = out.shape[:2]
    for e, fator, dt in ativos:
        forca = e["intensidade"] * fator
        if forca <= 0:
            continue
        tipo = e["tipo"]
        if tipo == "flash":
            out = out * (1 + forca) + 60 * forca
        elif tipo == "zoom":
            # forca é a fração de aproximação (intensidade 0,05 = 5%)
            s = 1 + forca * 0.5
            nh, nw = int(h / s), int(w / s)
            y0, x0 = (h - nh) // 2, (w - nw) // 2
            out = cv2.resize(out[y0:y0 + nh, x0:x0 + nw], (w, h), interpolation=cv2.INTER_LINEAR)
        elif tipo == "shake":
            # forca é fração da largura; desloca com oscilação senoidal de 25 Hz
            amp = forca * largura_base
            dx = int(amp * np.sin(2 * np.pi * 25 * dt))
            dy = int(amp * np.cos(2 * np.pi * 31 * dt))
            out = np.roll(out, (dy, dx), axis=(0, 1))
        elif tipo == "cor":
            # ajuste de contraste simples, sem mexer na cor de forma estranha
            media = out.mean()
            out = (out - media) * (1 + forca * 0.3) + media
    return np.clip(out, 0, 255).astype(np.uint8)


def alvo_tamanho(w, h, qualidade):
    if w >= h:
        nh = ALVO_LADO_MENOR[qualidade]
        nw = round(w * nh / h)
    else:
        nw = ALVO_LADO_MENOR[qualidade]
        nh = round(h * nw / w)
    return nw + nw % 2, nh + nh % 2


def nitidez(frame):
    borrado = cv2.GaussianBlur(frame, (0, 0), 2.0)
    return cv2.addWeighted(frame, 1.6, borrado, -0.6, 0)


def main():
    p = argparse.ArgumentParser(description="Renderiza um plano de efeitos")
    p.add_argument("clipe")
    p.add_argument("plano")
    p.add_argument("--saida", default="final.mp4")
    p.add_argument("--qualidade", choices=["4k", "720p"], default="720p")
    args = p.parse_args()

    with open(args.plano, encoding="utf-8") as f:
        plano = json.load(f)

    cap = cv2.VideoCapture(args.clipe)
    if not cap.isOpened():
        raise SystemExit(f"Não consegui abrir {args.clipe}")
    fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
    w0 = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
    h0 = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
    total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
    duracao = total / fps

    erros = validar(plano, duracao)
    if erros:
        print("PLANO REJEITADO:")
        for e in erros:
            print("  -", e)
        sys.exit(2)

    nw, nh = alvo_tamanho(w0, h0, args.qualidade)
    print(f"Original: {w0}x{h0} | Saída: {nw}x{nh} | {args.qualidade} | {len(plano['efeitos'])} efeitos")

    tmp = tempfile.mktemp(suffix=".mp4")
    writer = cv2.VideoWriter(tmp, cv2.VideoWriter_fourcc(*"mp4v"), fps, (nw, nh))
    efeitos = plano["efeitos"]
    i = 0
    while True:
        ok, frame = cap.read()
        if not ok:
            break
        t = i / fps
        ativos = efeito_ativo(efeitos, t)
        if ativos:
            frame = aplicar(frame, ativos, w0)
        frame = cv2.resize(frame, (nw, nh), interpolation=cv2.INTER_CUBIC)
        frame = nitidez(frame)
        writer.write(frame)
        i += 1
        if i % int(fps * 2) == 0:
            print(f"  progresso: {100 * i / total:.0f}%")
    cap.release()
    writer.release()

    # junta vídeo final com o áudio original do clipe
    cmd = [
        "ffmpeg", "-y", "-loglevel", "error",
        "-i", tmp, "-i", args.clipe,
        "-map", "0:v:0", "-map", "1:a:0?",
        "-c:v", "libx264", "-preset", "medium", "-b:v", BITRATE[args.qualidade],
        "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "192k", "-shortest",
        args.saida,
    ]
    resultado = subprocess.run(cmd, capture_output=True, text=True)
    os.remove(tmp)
    if resultado.returncode != 0:
        print("ERRO no FFmpeg:", resultado.stderr[-800:], file=sys.stderr)
        sys.exit(1)
    print(f"PRONTO: {args.saida} criado")


if __name__ == "__main__":
    main()
