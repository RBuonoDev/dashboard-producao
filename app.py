"""
Dashboard de Monitoramento da Produção
--------------------------------------
Backend em Python (Flask).

  * Fabrica      -> simula o chão de fábrica (máquinas produzindo e parando)
  * Banco SQLite -> guarda as ORDENS DE PRODUÇÃO digitadas na aba "Ordens"
  * snapshot()   -> junta simulação + ordens e CALCULA os indicadores
                    (produção, meta, refugo, OEE, paradas) que o painel mostra

Rodar localmente:
    pip install -r requirements.txt
    python app.py
    -> abrir http://localhost:5000
"""

import csv
import io
import os
import random
import sqlite3
import threading
import time
from datetime import datetime, timedelta

from flask import Flask, Response, jsonify, request, send_from_directory

VELOCIDADE_SIM = int(os.environ.get("VELOCIDADE_SIM", 30))  # 1 s real = 30 s de fábrica
HORAS_HISTORICO = 12
DB_PATH = os.environ.get("DB_PATH", os.path.join(os.path.dirname(os.path.abspath(__file__)), "producao.db"))
FATOR_META = 0.85  # meta = 85% da capacidade nominal

MOTIVOS_PARADA = [
    ("Falta de material", 0.30),
    ("Quebra mecânica", 0.20),
    ("Troca de ferramenta", 0.18),
    ("Ajuste de qualidade", 0.14),
    ("Falta de operador", 0.10),
    ("Falha elétrica", 0.08),
]
STATUS = ("operando", "parada", "manutencao", "setup")
STATUS_ORDEM = ("Planejada", "Em produção", "Concluída")

MAQUINAS_BASE = [
    # id, nome, setor, velocidade nominal (peças/min)
    ("INJ-01", "Injetora 01", "Injeção", 12),
    ("INJ-02", "Injetora 02", "Injeção", 12),
    ("INJ-03", "Injetora 03", "Injeção", 10),
    ("INJ-04", "Injetora 04", "Injeção", 10),
    ("USI-01", "Torno CNC 01", "Usinagem", 4),
    ("USI-02", "Torno CNC 02", "Usinagem", 4),
    ("USI-03", "Centro de Usinagem", "Usinagem", 3),
    ("EST-01", "Prensa 01", "Estamparia", 20),
    ("EST-02", "Prensa 02", "Estamparia", 20),
    ("EST-03", "Prensa 03", "Estamparia", 18),
    ("MON-01", "Linha de Montagem A", "Montagem", 8),
    ("MON-02", "Linha de Montagem B", "Montagem", 8),
]

ORDENS_EXEMPLO = [
    # numero, produto, maquina, operador, planejada, boas, refugo, parada_min, motivo, status
    ("OP-2026-0001", "Tampa plástica 50 mm", "INJ-01", "Carlos Silva", 5000, 3200, 85, 12, "Troca de ferramenta", "Em produção"),
    ("OP-2026-0002", "Eixo usinado 20 mm", "USI-01", "Ana Souza", 800, 800, 14, 0, "", "Concluída"),
    ("OP-2026-0003", "Suporte metálico L", "EST-02", "Marcos Lima", 12000, 4500, 160, 25, "Falta de material", "Em produção"),
    ("OP-2026-0004", "Kit montagem painel", "MON-01", "Júlia Rocha", 1500, 0, 0, 0, "", "Planejada"),
]


# ======================================================================
# Banco de dados (ordens de produção)
# ======================================================================
def db():
    con = sqlite3.connect(DB_PATH)
    con.row_factory = sqlite3.Row
    return con


def init_db():
    with db() as con:
        con.execute("""
            CREATE TABLE IF NOT EXISTS ordens (
                id            INTEGER PRIMARY KEY AUTOINCREMENT,
                numero        TEXT UNIQUE NOT NULL,
                produto       TEXT NOT NULL,
                maquina_id    TEXT NOT NULL,
                operador      TEXT,
                qtd_planejada INTEGER NOT NULL,
                qtd_boa       INTEGER NOT NULL DEFAULT 0,
                refugo        INTEGER NOT NULL DEFAULT 0,
                parada_min    REAL    NOT NULL DEFAULT 0,
                motivo_parada TEXT,
                status        TEXT NOT NULL,
                criada_em     TEXT NOT NULL
            )""")
        if con.execute("SELECT COUNT(*) FROM ordens").fetchone()[0] == 0:
            agora = datetime.now().strftime("%d/%m/%Y %H:%M")
            con.executemany(
                "INSERT INTO ordens (numero, produto, maquina_id, operador, qtd_planejada, qtd_boa,"
                " refugo, parada_min, motivo_parada, status, criada_em) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                [o + (agora,) for o in ORDENS_EXEMPLO],
            )


def listar_ordens():
    with db() as con:
        return [dict(r) for r in con.execute("SELECT * FROM ordens ORDER BY id DESC")]


def proximo_numero():
    with db() as con:
        n = con.execute("SELECT COALESCE(MAX(id), 0) + 1 FROM ordens").fetchone()[0]
    return f"OP-{datetime.now().year}-{n:04d}"


# ======================================================================
# Simulação do chão de fábrica
# ======================================================================
def escolher_motivo():
    r, acum = random.random(), 0.0
    for motivo, peso in MOTIVOS_PARADA:
        acum += peso
        if r <= acum:
            return motivo
    return MOTIVOS_PARADA[-1][0]


class Maquina:
    def __init__(self, mid, nome, setor, nominal):
        self.id, self.nome, self.setor, self.nominal = mid, nome, setor, nominal
        self.status = "operando"
        self.motivo = None
        self.parada_desde = None
        self.duracao_prevista = 0
        self.produzido = 0.0
        self.refugo = 0.0
        self.seg_operando = 0.0
        self.seg_planejado = 0.0
        self.seg_ideal = 0.0
        self.velocidade = nominal
        self.temperatura = random.uniform(45, 60)
        self.paradas_turno = 0
        self.taxa_refugo = random.uniform(0.01, 0.04)

    def iniciar_parada(self, agora, status="parada", motivo=None, minutos=None):
        self.status = status
        if status == "manutencao":
            self.motivo = motivo or "Manutenção preventiva"
            dur = random.uniform(20, 50)
        elif status == "setup":
            self.motivo = motivo or "Setup / troca de produto"
            dur = random.uniform(10, 25)
        else:
            self.motivo = motivo or escolher_motivo()
            dur = random.uniform(4, 35)
        self.duracao_prevista = (minutos or dur) * 60
        self.parada_desde = agora
        self.paradas_turno += 1
        self.velocidade = 0

    def passo(self, dt, agora):
        self.seg_planejado += dt
        if self.status == "operando":
            self.seg_operando += dt
            alvo = self.nominal * random.uniform(0.75, 1.02)
            self.velocidade += (alvo - self.velocidade) * 0.3
            pecas = self.velocidade * dt / 60
            ruins = pecas * self.taxa_refugo * random.uniform(0.5, 1.6)
            self.produzido += pecas - ruins
            self.refugo += ruins
            self.seg_ideal += pecas / self.nominal * 60
            self.temperatura += (random.uniform(58, 74) - self.temperatura) * 0.1
            if random.random() < dt / (70 * 60):
                r = random.random()
                self.iniciar_parada(agora, "setup" if r < 0.12 else "manutencao" if r < 0.2 else "parada")
        else:
            self.temperatura += (random.uniform(30, 40) - self.temperatura) * 0.05
            if (agora - self.parada_desde).total_seconds() >= self.duracao_prevista:
                self.status, self.motivo, self.parada_desde = "operando", None, None
                self.velocidade = self.nominal * 0.6

    def calcular(self, agora, ordens):
        """
        AQUI ESTÁ O CÁLCULO. Soma o que a máquina produziu (simulação)
        com o que foi apontado nas ordens dessa máquina e calcula o OEE.
        """
        minhas = [o for o in ordens if o["maquina_id"] == self.id]
        boas = self.produzido + sum(o["qtd_boa"] for o in minhas)
        refugo = self.refugo + sum(o["refugo"] for o in minhas)
        parada_ordens_s = sum(o["parada_min"] for o in minhas) * 60

        # tempo que as peças das ordens levam na velocidade nominal da máquina
        tempo_ordens = sum(o["qtd_boa"] + o["refugo"] for o in minhas) / self.nominal * 60
        tempo_ideal = self.seg_ideal + tempo_ordens
        tempo_operando_total = self.seg_operando + tempo_ordens
        tempo_planejado = self.seg_planejado + tempo_ordens + parada_ordens_s

        disp = tempo_operando_total / tempo_planejado if tempo_planejado else 0
        desemp = min(tempo_ideal / tempo_operando_total, 1) if tempo_operando_total else 0
        qual = boas / (boas + refugo) if boas + refugo else 1
        oee = disp * desemp * qual
        meta = self.nominal * self.seg_planejado / 60 * FATOR_META

        atual = next((o for o in minhas if o["status"] == "Em produção"), None)
        return {
            "id": self.id, "nome": self.nome, "setor": self.setor,
            "status": self.status, "motivo": self.motivo,
            "parada_min": round((agora - self.parada_desde).total_seconds() / 60, 1) if self.parada_desde else 0,
            "velocidade": round(self.velocidade, 1), "nominal": self.nominal,
            "produzido": int(boas), "refugo": int(refugo), "meta": int(meta),
            "temperatura": round(self.temperatura, 1),
            "paradas_turno": self.paradas_turno + sum(1 for o in minhas if o["parada_min"] > 0),
            "disponibilidade": round(disp * 100, 1), "desempenho": round(desemp * 100, 1),
            "qualidade": round(qual * 100, 1), "oee": round(oee * 100, 1),
            "ordem_atual": {
                "numero": atual["numero"], "produto": atual["produto"],
                "progresso": round(min(atual["qtd_boa"] / atual["qtd_planejada"], 1) * 100, 1),
            } if atual else None,
        }


class Fabrica:
    def __init__(self):
        self.lock = threading.Lock()
        self.maquinas = [Maquina(*m) for m in MAQUINAS_BASE]
        self.por_id = {m.id: m for m in self.maquinas}
        self.simulacao_ativa = True
        self.relogio = datetime.now().replace(minute=0, second=0, microsecond=0) - timedelta(hours=HORAS_HISTORICO)
        self.historico, self.eventos = [], []
        self._pecas_hora = 0.0
        self._hora_atual = self.relogio.hour
        for _ in range(HORAS_HISTORICO * 60):
            self._passo(60)
        self._ultimo_real = time.time()

    def registrar_evento(self, m):
        self.eventos.insert(0, {"hora": self.relogio.strftime("%H:%M"), "maquina": m.nome,
                                "tipo": m.status, "motivo": m.motivo})
        del self.eventos[40:]

    def _passo(self, dt):
        self.relogio += timedelta(seconds=dt)
        antes = sum(m.produzido for m in self.maquinas)
        for m in self.maquinas:
            estava = m.status
            m.passo(dt, self.relogio)
            if estava == "operando" and m.status != "operando":
                self.registrar_evento(m)
        self._pecas_hora += sum(m.produzido for m in self.maquinas) - antes
        if self.relogio.hour != self._hora_atual:
            self.historico.append({
                "hora": (self.relogio - timedelta(hours=1)).strftime("%H:00"),
                "pecas": int(self._pecas_hora), "meta": int(self.meta_hora())})
            del self.historico[:-HORAS_HISTORICO]
            self._pecas_hora = 0.0
            self._hora_atual = self.relogio.hour

    def meta_hora(self):
        return sum(m.nominal for m in self.maquinas) * 60 * FATOR_META

    def atualizar(self):
        with self.lock:
            agora = time.time()
            decorrido = min(agora - self._ultimo_real, 600) * VELOCIDADE_SIM
            self._ultimo_real = agora
            if not self.simulacao_ativa:
                return
            while decorrido > 0:
                dt = min(decorrido, 10)
                self._passo(dt)
                decorrido -= dt

    def adicionar_na_hora(self, pecas):
        with self.lock:
            self._pecas_hora += pecas

    def parar_maquina(self, mid, motivo, minutos):
        with self.lock:
            m = self.por_id[mid]
            m.iniciar_parada(self.relogio, "manutencao" if "Manuten" in motivo else
                             "setup" if "Setup" in motivo else "parada", motivo, minutos)
            self.registrar_evento(m)

    def snapshot(self):
        self.atualizar()
        ordens = listar_ordens()
        with self.lock:
            maqs = [m.calcular(self.relogio, ordens) for m in self.maquinas]
            n = len(maqs)
            produzido = sum(m["produzido"] for m in maqs)
            meta = sum(m["meta"] for m in maqs)
            refugo = sum(m["refugo"] for m in maqs)
            return {
                "atualizado_em": self.relogio.strftime("%d/%m/%Y %H:%M:%S"),
                "simulacao_ativa": self.simulacao_ativa,
                "resumo": {
                    "produzido": produzido, "meta": meta,
                    "atingimento": round(produzido / meta * 100, 1) if meta else 0,
                    "refugo": refugo,
                    "taxa_refugo": round(refugo / (produzido + refugo) * 100, 2) if produzido else 0,
                    "oee": round(sum(m["oee"] for m in maqs) / n, 1),
                    "disponibilidade": round(sum(m["disponibilidade"] for m in maqs) / n, 1),
                    "desempenho": round(sum(m["desempenho"] for m in maqs) / n, 1),
                    "qualidade": round(sum(m["qualidade"] for m in maqs) / n, 1),
                    "status": {s: sum(1 for m in maqs if m["status"] == s) for s in STATUS},
                    "ritmo_hora": int(self._pecas_hora), "meta_hora": int(self.meta_hora()),
                    "total_maquinas": n,
                    "ordens": {s: sum(1 for o in ordens if o["status"] == s) for s in STATUS_ORDEM},
                },
                "maquinas": maqs,
                "historico": list(self.historico),
                "eventos": self.eventos[:15],
                "ordens": ordens,
            }


# ======================================================================
# Rotas (site + API)
# ======================================================================
init_db()
fabrica = Fabrica()
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
app = Flask(__name__, static_folder=None)


@app.route("/")
def index():
    return send_from_directory(BASE_DIR, "index.html")


@app.route("/api/status")
def api_status():
    return jsonify(fabrica.snapshot())


@app.route("/api/ordens", methods=["GET"])
def api_listar_ordens():
    return jsonify({"ordens": listar_ordens(), "proximo_numero": proximo_numero()})


def _int(v, campo, minimo=0):
    try:
        n = int(float(v or 0))
    except (TypeError, ValueError):
        raise ValueError(f"'{campo}' precisa ser um número")
    if n < minimo:
        raise ValueError(f"'{campo}' deve ser no mínimo {minimo}")
    return n


@app.route("/api/ordens", methods=["POST"])
def api_criar_ordem():
    d = request.get_json(silent=True) or {}
    try:
        numero = (d.get("numero") or "").strip() or proximo_numero()
        produto = (d.get("produto") or "").strip()
        maquina = d.get("maquina_id")
        status = d.get("status") or "Em produção"
        if not produto:
            raise ValueError("Informe o produto")
        if maquina not in fabrica.por_id:
            raise ValueError("Máquina inválida")
        if status not in STATUS_ORDEM:
            raise ValueError("Status inválido")
        planejada = _int(d.get("qtd_planejada"), "Quantidade planejada", 1)
        boa = _int(d.get("qtd_boa"), "Peças boas")
        refugo = _int(d.get("refugo"), "Refugo")
        parada = _int(d.get("parada_min"), "Tempo de parada")
        motivo = (d.get("motivo_parada") or "").strip() if parada else ""
    except ValueError as e:
        return jsonify({"erro": str(e)}), 400

    try:
        with db() as con:
            con.execute(
                "INSERT INTO ordens (numero, produto, maquina_id, operador, qtd_planejada, qtd_boa,"
                " refugo, parada_min, motivo_parada, status, criada_em) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (numero, produto, maquina, (d.get("operador") or "").strip(), planejada, boa, refugo,
                 parada, motivo, status, datetime.now().strftime("%d/%m/%Y %H:%M")))
    except sqlite3.IntegrityError:
        return jsonify({"erro": f"Já existe a ordem {numero}"}), 409

    fabrica.adicionar_na_hora(boa)
    if d.get("parar_agora") and parada:
        fabrica.parar_maquina(maquina, motivo or "Parada informada na ordem", parada)
    return jsonify({"ok": True, "numero": numero}), 201


@app.route("/api/ordens/<int:oid>", methods=["PATCH"])
def api_apontar(oid):
    """Apontamento: soma peças/refugo a uma ordem existente ou muda o status."""
    d = request.get_json(silent=True) or {}
    try:
        add_boa = _int(d.get("add_boa"), "Peças boas")
        add_ref = _int(d.get("add_refugo"), "Refugo")
        status = d.get("status")
        if status and status not in STATUS_ORDEM:
            raise ValueError("Status inválido")
    except ValueError as e:
        return jsonify({"erro": str(e)}), 400
    with db() as con:
        cur = con.execute("UPDATE ordens SET qtd_boa = qtd_boa + ?, refugo = refugo + ?,"
                          " status = COALESCE(?, status) WHERE id = ?", (add_boa, add_ref, status, oid))
        if cur.rowcount == 0:
            return jsonify({"erro": "Ordem não encontrada"}), 404
    fabrica.adicionar_na_hora(add_boa)
    return jsonify({"ok": True})


@app.route("/api/ordens/<int:oid>", methods=["DELETE"])
def api_excluir(oid):
    with db() as con:
        con.execute("DELETE FROM ordens WHERE id = ?", (oid,))
    return jsonify({"ok": True})


@app.route("/api/simulacao", methods=["POST"])
def api_simulacao():
    d = request.get_json(silent=True) or {}
    fabrica.simulacao_ativa = bool(d.get("ativa", True))
    return jsonify({"simulacao_ativa": fabrica.simulacao_ativa})


@app.route("/api/maquinas/<mid>")
def api_maquina(mid):
    for m in fabrica.snapshot()["maquinas"]:
        if m["id"].lower() == mid.lower():
            return jsonify(m)
    return jsonify({"erro": "máquina não encontrada"}), 404


@app.route("/api/export.csv")
def exportar_csv():
    tipo = request.args.get("tipo", "maquinas")
    linhas = listar_ordens() if tipo == "ordens" else [
        {k: v for k, v in m.items() if k != "ordem_atual"} for m in fabrica.snapshot()["maquinas"]]
    buf = io.StringIO()
    if linhas:
        w = csv.DictWriter(buf, fieldnames=list(linhas[0].keys()), delimiter=";")
        w.writeheader()
        w.writerows(linhas)
    return Response(buf.getvalue().encode("utf-8-sig"), mimetype="text/csv",
                    headers={"Content-Disposition": f"attachment; filename={tipo}.csv"})


@app.route("/health")
def health():
    return {"ok": True}


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 5000)), debug=False)
