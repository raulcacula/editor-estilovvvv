"""Serviço de edição: recebe o clipe (já cortado), um exemplo opcional e um pedido,
mede o exemplo, monta um plano de efeitos e devolve o vídeo renderizado."""
import json
import os
import subprocess
import sys
import tempfile

import cv2
import numpy as np
from fastapi import FastAPI, File, Form, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import medir_exemplo as medir  # noqa: E402

app = FastAPI(title="Editor com estilo")
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])

PRESETS = {
    # usados quando não há exemplo: valores aproximados, sinalizados ao usuário
    "rapido": {"zoom": 0.05, "shake": 0.01, "flash": 0.6, "a_cada": 1},
    "suave": {"zoom": 0.02, "shake": 0.0, "flash": 0.0, "a_cada": 2},
    "impacto": {"zoom": 0.08, "shake": 0.015, "flash": 0.8, "a_cada": 1},
    "limpo": {"zoom": 0.0, "shake": 0.0, "flash": 0.0, "a_cada": 1},
}


def escolher_preset(pedido):
    p = (pedido or "").lower()
    if "suave" in p or "calmo" in p:
        return "suave"
    if "impacto" in p or "drop" in p or "refrão" in p or "refrao" in p:
        return "impacto"
    if "limpo" in p or "sem efeito" in p:
        return "limpo"
    return "rapido"


def plano_do_exemplo(perfil, cortes_usuario, pedido):
    """Copia, para cada corte do usuário, o efeito medido no exemplo no mesmo ciclo."""
    cortes_ex = perfil["efeitos_por_corte"]
    if not cortes_ex:
        return None
    efeitos = []
    for i, t in enumerate(cortes_usuario):
        ref = cortes_ex[i % len(cortes_ex)]
        curva = ref["curva_zoom"]
        zoom_max = max((p["escala"] for p in curva), default=1.0) - 1.0
        if zoom_max > 0.005:
            efeitos.append({"tipo": "zoom", "inicio": t, "duracao": 0.35,
                            "intensidade": round(min(zoom_max, 0.12), 3),
                            "motivo": f"zoom medido no exemplo, corte {ref['corte']}"})
        if ref.get("shake_pct"):
            efeitos.append({"tipo": "shake", "inicio": t, "duracao": 0.35,
                            "intensidade": round(min(ref["shake_pct"] / 100, 0.03), 4),
                            "motivo": f"shake medido no exemplo, corte {ref['corte']}"})
    # flashes: copiados pelo corte do exemplo a que pertencem, na mesma posição relativa
    for i, t in enumerate(cortes_usuario):
        dono = i % len(cortes_ex)
        for ev in perfil["flashes"]:
            if ev.get("corte_idx") == dono and ev.get("apos_corte_s") is not None:
                efeitos.append({"tipo": "flash", "inicio": round(t + ev["apos_corte_s"], 3), "duracao": 0.12,
                                "intensidade": round(min(max(ev["intensidade"] / 255, 0.2), 1.0), 3),
                                "motivo": "flash medido no exemplo"})
    return {"resumo": "cortes do usuário com efeitos copiados do exemplo", "origem": "exemplo",
            "efeitos": efeitos, "justificativa": f"Pedido do usuário: {pedido or 'nenhum'}."}


def plano_do_preset(cortes_usuario, nome):
    p = PRESETS[nome]
    efeitos = []
    for k, t in enumerate(cortes_usuario):
        if k % p["a_cada"]:
            continue
        if p["zoom"]:
            efeitos.append({"tipo": "zoom", "inicio": t, "duracao": 0.35,
                            "intensidade": p["zoom"], "motivo": f"preset {nome}"})
        if p["shake"]:
            efeitos.append({"tipo": "shake", "inicio": t, "duracao": 0.35,
                            "intensidade": p["shake"], "motivo": f"preset {nome}"})
        if p["flash"]:
            efeitos.append({"tipo": "flash", "inicio": t, "duracao": 0.12,
                            "intensidade": p["flash"], "motivo": f"preset {nome}"})
    return {"resumo": f"estilo aproximado: {nome} (sem exemplo)", "origem": "preset",
            "efeitos": efeitos, "justificativa": "Sem vídeo de exemplo: usado preset aproximado."}


@app.get("/health")
def health():
    return {"ok": True}


@app.post("/editar")
async def editar(clipe: UploadFile = File(...), exemplo: UploadFile | None = File(None),
                 pedido: str = Form(""), qualidade: str = Form("720p")):
    if qualidade not in ("720p", "4k"):
        return JSONResponse({"erro": "qualidade deve ser 720p ou 4k"}, status_code=400)
    pasta = tempfile.mkdtemp()
    caminho_clipe = os.path.join(pasta, "clipe.mp4")
    with open(caminho_clipe, "wb") as f:
        f.write(await clipe.read())

    try:
        fps, cin, _ = medir.ler(caminho_clipe)
    except SystemExit as e:
        return JSONResponse({"erro": f"não consegui ler o clipe: {e}"}, status_code=400)
    cortes_usuario = [c / fps for c in medir.achar_cortes(cin, fps)[1:]]
    log = [f"Clipe: {len(cin)/fps:.2f}s, {len(cortes_usuario)+1} planos"]

    plano = None
    if exemplo is not None and exemplo.filename:
        caminho_ex = os.path.join(pasta, "exemplo.mp4")
        with open(caminho_ex, "wb") as f:
            f.write(await exemplo.read())
        fps_e, cin_e, _ = medir.ler(caminho_ex)
        cortes_ex = medir.achar_cortes(cin_e, fps_e)
        perfil = {
            "efeitos_por_corte": [],
            "flashes": medir.flashes(cin_e, fps_e),
        }
        for k, inicio in enumerate(cortes_ex):
            curva, dx, dy = medir.medir_corte(cin_e, inicio, fps_e)
            perfil["efeitos_por_corte"].append({
                "corte": k + 1, "instante": round(inicio / fps_e, 3),
                "curva_zoom": curva, "shake_pct": medir.shake(dx, dy, medir.LARGURA)})
        for ev in perfil["flashes"]:
            donos = [k for k, c in enumerate(perfil["efeitos_por_corte"]) if c["instante"] <= ev["instante"]]
            if donos:
                ev["corte_idx"] = donos[-1]
                ev["apos_corte_s"] = round(ev["instante"] - perfil["efeitos_por_corte"][donos[-1]]["instante"], 3)
            else:
                ev["corte_idx"] = None
                ev["apos_corte_s"] = None
        plano = plano_do_exemplo(perfil, cortes_usuario, pedido)
        log.append(f"Exemplo: {len(cortes_ex)} cortes, {len(perfil['flashes'])} flashes medidos")
        if plano is None:
            log.append("Exemplo sem cortes medidos: usando preset.")
    if plano is None:
        nome = escolher_preset(pedido)
        plano = plano_do_preset(cortes_usuario, nome)
        log.append(f"Sem exemplo: preset '{nome}' (aproximação)")

    if not plano["efeitos"]:
        return JSONResponse({"erro": "nenhum efeito foi escolhido para este clipe", "log": log}, status_code=422)

    caminho_plano = os.path.join(pasta, "plano.json")
    with open(caminho_plano, "w", encoding="utf-8") as f:
        json.dump(plano, f, ensure_ascii=False, indent=2)
    saida = os.path.join(pasta, "final.mp4")
            r = subprocess.run([sys.executable, os.path.join(os.path.dirname(os.path.abspath(__file__)), "renderizar.py"),
                        caminho_clipe, caminho_plano, "--saida", saida, "--qualidade", qualidade],
                       capture_output=True, text=True)
    if r.returncode != 0:
        return JSONResponse({"erro": "falha na renderização", "detalhe": (r.stdout + r.stderr)[-800:],
                             "log": log}, status_code=500)
    log.append(f"Renderizado em {qualidade}: {len(plano['efeitos'])} efeitos aplicados")
    return FileResponse(saida, media_type="video/mp4", filename="edit_final.mp4",
                        headers={"X-Log": json.dumps(log, ensure_ascii=False),
                                 "X-Plano": json.dumps(plano, ensure_ascii=False)[:4000],
                                 "Access-Control-Expose-Headers": "X-Log, X-Plano"})
