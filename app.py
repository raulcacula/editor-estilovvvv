"""Serviço de edição em segundo plano: recebe os arquivos, devolve um número de tarefa
e processa sem manter a conexão aberta."""
import json
import os
import subprocess
import sys
import tempfile
import threading
import uuid

from fastapi import FastAPI, File, Form, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import medir_exemplo as medir  # noqa: E402

app = FastAPI(title="Editor com estilo")
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])

TAREFAS = {}
PASTA_BASE = os.path.dirname(os.path.abspath(__file__))
RENDERIZADOR = os.path.join(PASTA_BASE, "renderizar.py")

PRESETS = {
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
    cortes_ex = perfil["efeitos_por_corte"]
    if not cortes_ex:
        return None
    efeitos = []
    for i, t in enumerate(cortes_usuario):
        ref = cortes_ex[i % len(cortes_ex)]
        zoom_max = max((p["escala"] for p in ref["curva_zoom"]), default=1.0) - 1.0
        if zoom_max > 0.005:
            efeitos.append({"tipo": "zoom", "inicio": t, "duracao": 0.35,
                            "intensidade": round(min(zoom_max, 0.12), 3),
                            "motivo": f"zoom medido no exemplo, corte {ref['corte']}"})
        if ref.get("shake_pct"):
            efeitos.append({"tipo": "shake", "inicio": t, "duracao": 0.35,
                            "intensidade": round(min(ref["shake_pct"] / 100, 0.03), 4),
                            "motivo": f"shake medido no exemplo, corte {ref['corte']}"})
    for i, t in enumerate(cortes_usuario):
        dono = i % len(cortes_ex)
        for ev in perfil["flashes"]:
            if ev.get("corte_idx") == dono and ev.get("apos_corte_s") is not None:
                efeitos.append({"tipo": "flash", "inicio": round(t + ev["apos_corte_s"], 3),
                                "duracao": 0.12,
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


def registrar(tarefa, mensagem):
    tarefa["log"].append(mensagem)


def processar(tarefa_id, caminho_clipe, caminho_exemplo, pedido, qualidade):
    tarefa = TAREFAS[tarefa_id]
    pasta = tarefa["pasta"]
    try:
        tarefa["status"] = "processando"
        fps, cin, _ = medir.ler(caminho_clipe)
        duracao_clipe = len(cin) / fps
        cortes_usuario = [c / fps for c in medir.achar_cortes(cin, fps)[1:]]
        registrar(tarefa, f"Clipe: {duracao_clipe:.2f}s, {len(cortes_usuario) + 1} planos")

        plano = None
        if caminho_exemplo:
            fps_e, cin_e, _ = medir.ler(caminho_exemplo)
            cortes_ex = medir.achar_cortes(cin_e, fps_e)
            perfil = {"efeitos_por_corte": [], "flashes": medir.flashes(cin_e, fps_e)}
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
            registrar(tarefa, f"Exemplo: {len(cortes_ex)} cortes, {len(perfil['flashes'])} flashes medidos")
            if plano is None:
                registrar(tarefa, "Exemplo sem cortes medidos: usando preset.")
        if plano is None:
            nome = escolher_preset(pedido)
            plano = plano_do_preset(cortes_usuario, nome)
            registrar(tarefa, f"Sem exemplo: preset '{nome}' (aproximação)")

        # remove efeitos que começam ou terminam depois do fim do clipe
        plano["efeitos"] = [e for e in plano["efeitos"]
                            if e["inicio"] + e["duracao"] <= duracao_clipe + 0.05]

        if not plano["efeitos"]:
            tarefa["status"] = "erro"
            tarefa["erro"] = "nenhum efeito cabe dentro deste clipe"
            return

        caminho_plano = os.path.join(pasta, "plano.json")
        with open(caminho_plano, "w", encoding="utf-8") as f:
            json.dump(plano, f, ensure_ascii=False, indent=2)
        tarefa["plano"] = plano

        saida = os.path.join(pasta, "final.mp4")
        r = subprocess.run([sys.executable, RENDERIZADOR, caminho_clipe, caminho_plano,
                            "--saida", saida, "--qualidade", qualidade],
                           capture_output=True, text=True)
        if r.returncode != 0:
            tarefa["status"] = "erro"
            tarefa["erro"] = "falha na renderização: " + (r.stdout + r.stderr)[-500:]
            return

        registrar(tarefa, f"Renderizado em {qualidade}: {len(plano['efeitos'])} efeitos aplicados")
        tarefa["saida"] = saida
        tarefa["status"] = "pronto"
    except SystemExit as e:
        tarefa["status"] = "erro"
        tarefa["erro"] = str(e)
    except Exception as e:
        tarefa["status"] = "erro"
        tarefa["erro"] = f"erro inesperado: {e}"


@app.get("/health")
def health():
    return {"ok": True}


@app.post("/jobs")
async def criar_job(clipe: UploadFile = File(...), exemplo: UploadFile | None = File(None),
                    pedido: str = Form(""), qualidade: str = Form("720p")):
    if qualidade not in ("720p", "4k"):
        return JSONResponse({"erro": "qualidade deve ser 720p ou 4k"}, status_code=400)
    tarefa_id = uuid.uuid4().hex[:12]
    pasta = tempfile.mkdtemp(prefix=f"job_{tarefa_id}_")
    caminho_clipe = os.path.join(pasta, "clipe.mp4")
    with open(caminho_clipe, "wb") as f:
        f.write(await clipe.read())
    caminho_exemplo = None
    if exemplo is not None and exemplo.filename:
        caminho_exemplo = os.path.join(pasta, "exemplo.mp4")
        with open(caminho_exemplo, "wb") as f:
            f.write(await exemplo.read())

    TAREFAS[tarefa_id] = {"status": "na_fila", "log": [], "erro": None, "plano": None,
                          "saida": None, "pasta": pasta}
    threading.Thread(target=processar,
                     args=(tarefa_id, caminho_clipe, caminho_exemplo, pedido, qualidade),
                     daemon=True).start()
    return {"job_id": tarefa_id, "status": "na_fila"}


@app.get("/jobs/{tarefa_id}")
def status_job(tarefa_id: str):
    tarefa = TAREFAS.get(tarefa_id)
    if tarefa is None:
        return JSONResponse({"erro": "tarefa não encontrada"}, status_code=404)
    resumo = None
    if tarefa["plano"]:
        resumo = {"resumo": tarefa["plano"]["resumo"], "origem": tarefa["plano"]["origem"],
                  "efeitos": len(tarefa["plano"]["efeitos"])}
    return {"status": tarefa["status"], "log": tarefa["log"], "erro": tarefa["erro"], "plano": resumo}


@app.get("/jobs/{tarefa_id}/video")
def video_job(tarefa_id: str):
    tarefa = TAREFAS.get(tarefa_id)
    if tarefa is None or tarefa["status"] != "pronto":
        return JSONResponse({"erro": "vídeo ainda não está pronto"}, status_code=409)
    return FileResponse(tarefa["saida"], media_type="video/mp4", filename="edit_final.mp4")
