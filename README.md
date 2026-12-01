# Dashboard de Monitoramento da Produção (Python + Flask)

Painel em tempo real do chão de fábrica: máquinas paradas, OEE, produção por hora × meta,
refugo, ranking de máquinas e log de paradas. Atualiza a cada 2 segundos.

## Estrutura

```
dashboard-producao/
├── app.py              # backend Flask + simulador da fábrica + API
├── index.html          # frontend (HTML/CSS/JS puro, sem build)
├── requirements.txt
└── render.yaml         # deploy com 1 clique no Render
```

## Rodar no seu computador

```bash
pip install -r requirements.txt
python app.py
```
Abra http://localhost:5000

## API

| Rota | Retorno |
|---|---|
| `GET /api/status` | resumo (OEE, produção, meta, refugo, contagem por status), máquinas, histórico por hora, eventos |
| `GET /api/maquinas/<id>` | dados de uma máquina (ex.: `/api/maquinas/INJ-01`) |
| `GET /api/export.csv` | planilha com o estado atual de todas as máquinas |
| `GET /api/export.csv?tipo=ordens` | planilha com todas as ordens |
| `GET /api/ordens` | lista de ordens de produção |
| `POST /api/ordens` | cria uma ordem (JSON: numero, produto, maquina_id, operador, qtd_planejada, qtd_boa, refugo, parada_min, motivo_parada, status, parar_agora) |
| `PATCH /api/ordens/<id>` | apontamento: `add_boa`, `add_refugo` e/ou `status` |
| `DELETE /api/ordens/<id>` | exclui a ordem |
| `POST /api/simulacao` | `{"ativa": false}` pausa a simulação automática |
| `GET /health` | verificação de saúde |

## Publicar com link público (grátis) — Render

1. Crie um repositório no GitHub e envie esta pasta inteira.
2. Entre em https://render.com (login com GitHub) → **New → Blueprint** → escolha o repositório.
   O `render.yaml` já configura tudo. (Ou **New → Web Service** com:
   Build `pip install -r requirements.txt`, Start `gunicorn app:app --workers 1 --threads 4 --bind 0.0.0.0:$PORT`.)
3. Em ~2 min você recebe um link `https://dashboard-producao-xxxx.onrender.com`.

Obs.: no plano grátis o serviço "dorme" após 15 min sem acesso; o primeiro acesso depois disso leva ~30 s.
Abra o link uns minutos antes da apresentação.

Alternativas equivalentes: Railway, PythonAnywhere (configurar WSGI apontando para `app`).

## Onde ficam as informações

- **Ordens de produção**: digitadas na aba *Ordens de produção* e gravadas no banco
  SQLite `producao.db` (criado automaticamente, já com 4 ordens de exemplo).
- **Produção automática das máquinas**: gerada pelo simulador em `app.py`.
- **Cálculo**: o método `Maquina.calcular()` em `app.py` soma as duas fontes e calcula
  produção, refugo, OEE e progresso das ordens. O painel apenas exibe o resultado.

Obs.: no plano grátis do Render o disco é temporário; ao reiniciar o serviço as ordens
voltam às de exemplo. Para guardar de forma permanente, use um banco PostgreSQL.

## Como funcionam os indicadores

- **OEE** = Disponibilidade × Desempenho × Qualidade
  - Disponibilidade = tempo operando / tempo planejado
  - Desempenho = tempo ideal para a produção obtida / tempo operando
  - Qualidade = peças boas / peças totais
- Peças das ordens contam como produzidas na velocidade nominal; o tempo de parada da
  ordem entra como tempo perdido (reduz a disponibilidade).
- **Meta** = 85% da capacidade nominal da máquina no tempo decorrido do turno.
- Status: Operando, Parada (falha, falta de material, etc.), Manutenção, Setup.

## Ligar a dados reais

Os dados são simulados pela classe `Fabrica` em `app.py` (1 s real = 30 s de fábrica;
ajuste com a variável de ambiente `VELOCIDADE_SIM`). Para usar dados reais, substitua
`Fabrica.snapshot()` por leituras do seu CLP (OPC-UA / Modbus), banco de dados (MES/ERP)
ou planilha, devolvendo o mesmo formato JSON — o frontend não precisa mudar.

Se `index.html` for aberto sem o backend, ele entra em modo **Demonstração** e simula os
dados no próprio navegador.
