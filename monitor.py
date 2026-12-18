"""
Radar de Super Odds - versão 4 (casas: Jogada7, Velvet, Play99, BR365, Betou; Telegram com filtros, painel completo).

Só LEITURA: não faz login, não aposta e não contorna verificação nenhuma.
Abre o site num navegador invisível (Playwright) e pede a lista de Super Odds
pela mesma API que o próprio site usa.

Tudo que é seu (token, chat, memória do que já foi avisado) fica em "sistema\\dados".
Atualizar o programa = trocar só este arquivo; a pasta "dados" não é tocada.
"""
import copy
import difflib
import html
import json
import os
import re
import sys
import threading
import time
import unicodedata
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
os.environ["PLAYWRIGHT_BROWSERS_PATH"] = "0"

PASTA = Path(__file__).resolve().parent
DADOS = PASTA / "dados"
ARQ_CONFIG = DADOS / "config.json"
ARQ_ESTADO = DADOS / "estado.json"
ARQ_FILTROS = DADOS / "filtros.json"
PASTA_LOGOS = DADOS / "logos"

INTERVALO = 10                # segundos entre leituras de cada casa
LIMITE_SEM_RESPOSTA = 60      # avisa se a casa ficar mais que isso sem responder
REPETIR_APOS = 12 * 3600      # não repete o mesmo aviso por 12 horas
MEMORIA_RECENTE = 30 * 60     # reinício rápido (<30 min) não "esquece" o que já estava no ar
PORTA_PAINEL = 8787
FUSO = timezone(timedelta(hours=-3))   # horário de Brasília

VARREDURA_S = 30              # Velvet: cada jogo é relido, no mínimo, a cada ~30 s
PARALELO = 2                  # Velvet: quantos jogos lê ao mesmo tempo

CONTADOR_URL = "https://sb2commongateway-altenar2.biahosted.com/api/BoostedBets/GetCountsByIntegration"

CASAS = [
    {
        "nome": "Jogada7",
        "tipo": "jogada7",
        "site": "https://jogada7.fun",
        "api": "/api/boosts",
        "link_jogo": "https://jogada7.fun/matches/{id}",
    },
    {
        "nome": "Velvet",
        "tipo": "velvet",
        "site": "https://velvetspin.live",
        "api": "/sports-native-api-apuesterapido4/api/v2",
        "integracao": "apuesterapido4",
        "contador_url": CONTADOR_URL,
        "link_jogo": "https://velvetspin.live/sports#/sport/{sport}/event/{id}",
    },
    {
        "nome": "Play99",
        "tipo": "velvet",              # mesma plataforma (Altenar) da Velvet
        "site": "https://99play.io/sports",
        "api": "/sports-native-api/api/v2",
        "integracao": "24games1",
        "contador_url": CONTADOR_URL,
        "link_jogo": "https://99play.io/sports#/sport/{sport}/event/{id}",
    },
    {
        "nome": "BR365",
        "tipo": "velvet",
        "site": "https://br365.io/sports",
        "api": "/sports-native-api/api/v2",
        "integracao": "24games2",
        "contador_url": CONTADOR_URL,
        "link_jogo": "https://br365.io/sports#/sport/{sport}/event/{id}",
    },
    {
        "nome": "Betou",
        "tipo": "velvet",
        "site": "https://betou.fun/sports",
        "api": "/sports-native-api/api/v2",      # a Betou não usa o parâmetro integration
        "contador_url": CONTADOR_URL,
        "integracao_contador": "apuesterapido5",
        "link_jogo": "https://betou.fun/sports#/sport/{sport}/event/{id}",
    },
]

ESPORTES = {"soccer": "Futebol", "basketball": "Basquete", "american_football": "Futebol americano",
            "tennis": "Tênis",
            "ice_hockey": "Hóquei", "volleyball": "Vôlei", "handball": "Handebol",
            "mma": "MMA"}
# Apelidos que o site pode usar para o mesmo esporte (juntados num código só)
APELIDO_ESPORTE = {"football": "american_football", "americanfootball": "american_football",
                   "amfootball": "american_football", "nfl": "american_football",
                   "futebol_americano": "american_football", "futebol": "soccer",
                   "basquete": "basketball"}
EMOJI_ESPORTE = {"soccer": "⚽", "basketball": "🏀", "american_football": "🏈", "tennis": "🎾",
                 "ice_hockey": "🏒", "volleyball": "🏐", "handball": "🤾", "mma": "🥊"}

JS_BUSCAR = """async (caminho) => {
  const r = await fetch(caminho, {headers: {accept: 'application/json'},
                                  cache: 'no-store', credentials: 'same-origin'});
  if (!r.ok) throw new Error('HTTP ' + r.status);
  return await r.json();
}"""

JS_POST = """async ([url, corpo]) => {
  const r = await fetch(url, {method: 'POST', headers: {'content-type': 'application/json',
                              accept: 'application/json'}, body: JSON.stringify(corpo),
                              cache: 'no-store'});
  if (!r.ok) throw new Error('HTTP ' + r.status);
  return await r.json();
}"""

JS_LOTE = """async ([caminhos, paralelo]) => {
  const saida = new Array(caminhos.length); let i = 0;
  async function trabalhador() {
    while (i < caminhos.length) {
      const k = i++;
      try {
        const r = await fetch(caminhos[k], {headers: {accept: 'application/json'},
                                            cache: 'no-store', credentials: 'same-origin'});
        if (!r.ok) throw new Error('HTTP ' + r.status);
        saida[k] = {ok: true, dados: await r.json()};
      } catch (e) { saida[k] = {ok: false, erro: String(e)}; }
    }
  }
  await Promise.all(Array.from({length: paralelo}, trabalhador));
  return saida;
}"""

MERCADOS = {"1x2": "Resultado final", "double_chance": "Dupla chance", "btts": "Ambos marcam",
            "total_goals": "Total de gols", "team_total": "Gols de um time",
            "asian_handicap": "Handicap", "correct_score": "Placar exato"}
OPCOES_DIAS = [0, 1, 2, 3, 5, 7]            # 0 = só hoje
OPCOES_DUPLA = [20, 30, 40, 50, 60, 80]
FILTROS_PADRAO = {
    "permitir_duplas": True,                 # simples sempre passam; duplas só acima de dupla_min_pct
    "dupla_min_pct": 40,                     # dupla só passa se o aumento for MAIOR que isso (%)
    "dias_a_frente": 3,                      # jogos de hoje até hoje + 3 dias
    "esportes": ["soccer", "basketball", "american_football"],
    "mercados_bloqueados": ["correct_score"],
    "boost_minimo": 10,                      # em %: 10% ou mais
    "ignorar_novos": True,                   # ignora ofertas "só para novos jogadores"
}

trava = threading.RLock()
painel = {"ofertas": {}, "erros": {}, "ultima_leitura": None}
FILTROS = copy.deepcopy(FILTROS_PADRAO)
ESTADO = None


def log(msg):
    print(time.strftime("%H:%M:%S"), msg, flush=True)


# ----------------------------------------------------------------------------
# Telegram
# ----------------------------------------------------------------------------
def tg(token, metodo, dados=None, timeout=30):
    req = urllib.request.Request(
        f"https://api.telegram.org/bot{token}/{metodo}",
        data=json.dumps(dados or {}).encode("utf-8"),
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=timeout) as r:
        resposta = json.load(r)
    if not resposta.get("ok"):
        raise RuntimeError(resposta.get("description", "erro do Telegram"))
    return resposta["result"]


def configurar():
    """Primeira vez: pede o token, descobre o chat sozinho e salva em dados."""
    print("\n=== PRIMEIRA CONFIGURAÇÃO DO TELEGRAM ===\n")
    print("Cole abaixo o token do seu bot (o que o @BotFather te deu) e aperte Enter.")
    token = input("Token: ").strip()
    try:
        bot = tg(token, "getMe")
    except Exception:
        print("\nEsse token não funcionou. Confira se copiou inteiro e tente de novo.")
        sys.exit(2)

    usuario = bot.get("username", "")
    print(f"\nBot encontrado: @{usuario}")
    print(f"Agora abra o Telegram, procure por @{usuario}, toque em INICIAR")
    print("(ou mande qualquer mensagem, como 'oi'). Estou esperando até 5 minutos...\n")

    limite = time.time() + 300
    offset = None
    chat = None
    while time.time() < limite and chat is None:
        try:
            pedido = {"timeout": 20, "allowed_updates": ["message"]}
            if offset is not None:
                pedido["offset"] = offset
            for u in tg(token, "getUpdates", pedido, timeout=40):
                offset = u["update_id"] + 1
                m = u.get("message") or {}
                c = m.get("chat") or {}
                if c.get("type") == "private":
                    chat = {"id": c["id"], "nome": c.get("first_name", ""),
                            "usuario": c.get("username", "")}
        except Exception:
            time.sleep(3)
    if chat is None:
        print("Não recebi nenhuma mensagem. Rode de novo e tente outra vez.")
        sys.exit(2)

    quem = chat["nome"] + (f" (@{chat['usuario']})" if chat["usuario"] else "")
    resp = input(f"Recebi uma mensagem de {quem}. Esse é você? [S/n] ").strip().lower()
    if resp in ("n", "nao", "não"):
        print("Tudo bem. Nada foi salvo. Rode de novo quando só você mandar mensagem ao bot.")
        sys.exit(2)

    cfg = {"token": token, "chat_id": chat["id"], "navegador_visivel": False}
    DADOS.mkdir(parents=True, exist_ok=True)
    salvar_json(ARQ_CONFIG, cfg)
    tg(token, "sendMessage", {"chat_id": chat["id"],
        "text": "✅ Radar de Super Odds conectado! Vou avisar aqui quando aparecer Super Odd nova."})
    print("\nPronto! Telegram configurado. Veja a mensagem que mandei para você.\n")
    return cfg


# ----------------------------------------------------------------------------
# Arquivos
# ----------------------------------------------------------------------------
def salvar_json(caminho, dados):
    tmp = caminho.with_suffix(".tmp")
    tmp.write_text(json.dumps(dados, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, caminho)


def carregar_json(caminho, padrao):
    try:
        return json.loads(caminho.read_text(encoding="utf-8"))
    except Exception:
        return padrao


# ----------------------------------------------------------------------------
# Filtros
# ----------------------------------------------------------------------------
def categoria_mercado(cod, nome=""):
    if "placar" in (nome or "").lower() or cod in ("correct_score", "cs"):
        return "correct_score"
    if cod.startswith("team_total"):
        return "team_total"
    return cod


def nome_categoria(cat):
    return MERCADOS.get(cat, cat.replace("_", " ").capitalize())


def agora_br():
    return datetime.now(FUSO)


def data_jogo(o):
    try:
        return datetime.fromisoformat(o["inicio_iso"].replace("Z", "+00:00")).astimezone(FUSO).date()
    except Exception:
        return None


def get_filtros():
    with trava:
        return copy.deepcopy(FILTROS)


def carregar_filtros():
    f = copy.deepcopy(FILTROS_PADRAO)
    salvo = carregar_json(ARQ_FILTROS, {})
    f.update({k: v for k, v in salvo.items()
              if k in FILTROS_PADRAO and isinstance(v, type(FILTROS_PADRAO[k]))})
    return f


def salvar_filtros():
    with trava:
        salvar_json(ARQ_FILTROS, FILTROS)


def motivo_filtro(o, f, hoje=None):
    """Devolve o motivo (texto) se a oferta NÃO deve ir para o Telegram; None se pode ir."""
    if o.get("sem_normal"):
        return "Sem odd normal no site (não dá para calcular o aumento)"
    n = o["n_selecoes"]
    if n == 2:
        if not f["permitir_duplas"]:
            return "Dupla (filtro: duplas desligadas)"
        if o["percent"] <= f["dupla_min_pct"]:
            return f'Dupla com aumento de {o["percent"]:g}% (filtro: duplas só acima de {f["dupla_min_pct"]:g}%)'
    elif n > 2:
        return f"Combinada com {n} seleções (filtro: só simples e duplas)"
    d = data_jogo(o)
    hoje = hoje or agora_br().date()
    if d is not None and d > hoje + timedelta(days=f["dias_a_frente"]):
        if f["dias_a_frente"] == 0:
            return f"Jogo em {d:%d/%m} (filtro: só hoje)"
        return f'Jogo em {d:%d/%m} (filtro: até {f["dias_a_frente"]} dia(s) à frente)'
    if o["esporte_cod"] not in f["esportes"]:
        return f'Esporte desligado: {o["esporte"]}'
    if o["mercado_cat"] in f["mercados_bloqueados"]:
        return f'Mercado bloqueado: {nome_categoria(o["mercado_cat"])}'
    if o["percent"] < f["boost_minimo"]:
        return f'Aumento de {o["percent"]:g}% (mínimo {f["boost_minimo"]:g}%)'
    if f["ignorar_novos"] and o.get("so_novatos"):
        return "Só para novos jogadores"
    return None


# ----------------------------------------------------------------------------
# Leitura da Jogada7
# ----------------------------------------------------------------------------
def fmt_odd(x):
    return f"{x:.2f}".replace(".", ",")


def fmt_linha(x):
    return f"{float(x):g}".replace(".", ",")


def mesma_linha(a, b):
    vazio_a, vazio_b = a in (None, ""), b in (None, "")
    if vazio_a or vazio_b:
        return vazio_a and vazio_b
    try:
        return float(a) == float(b)
    except ValueError:
        return str(a) == str(b)


def achar_selecao(jogo, chave):
    """A chave vem assim: c|mercado|resultado|linha  (ex.: c|total_goals|over|3.5)."""
    _, mercado, resultado, linha = (chave.split("|") + ["", "", "", ""])[:4]
    for mer in (jogo.get("odds") or {}).get("main", []):
        for s in mer.get("selections", []):
            c = s.get("canonical") or {}
            if (c.get("market") == mercado and c.get("outcome") == resultado
                    and mesma_linha(c.get("line"), linha)):
                return mer, s
    return None, None


def hora_local(iso):
    try:
        dt = datetime.fromisoformat(iso.replace("Z", "+00:00")).astimezone(FUSO)
        return dt.strftime("%d/%m %H:%M")
    except Exception:
        return iso or ""


def interpretar_jogada7(dados, casa):
    """Transforma a resposta de /api/boosts numa lista de Super Odds."""
    jogos = {m["id"]: m for m in dados.get("matches", [])}
    ofertas, ignoradas = [], 0
    for b in dados.get("boosts", []):
        jogo = jogos.get(b.get("matchId"))
        chaves = b.get("keys") or []
        if not jogo or b.get("kind") != "odds" or len(chaves) != 1:
            ignoradas += 1       # formatos que ainda não conhecemos
            continue
        mer, sel = achar_selecao(jogo, chaves[0])
        if not sel or not sel.get("price"):
            ignoradas += 1
            continue

        normal = float(sel["price"])
        pct = float(b.get("percent") or 0)
        if b.get("fixedPrice"):
            turbinada = float(b["fixedPrice"])
        else:
            turbinada = round(normal * (1 + pct / 100), 2)   # conferido no site: 1,41 -> 1,69

        cod_mercado = chaves[0].split("|")[1] if "|" in chaves[0] else ""
        nome_sel = sel.get("name", "")
        if sel.get("line") is not None and fmt_linha(sel["line"]) not in nome_sel:
            nome_sel = f"{nome_sel} {fmt_linha(sel['line'])}".strip()

        times = jogo.get("teams", {})
        casa_t = (times.get("home") or {}).get("name", "?")
        fora_t = (times.get("away") or {}).get("name", "?")
        esporte = (jogo.get("sport") or "").lower().replace("-", "_").replace(" ", "_")
        esporte = APELIDO_ESPORTE.get(esporte, esporte)
        ofertas.append({
            "id": f'{casa["nome"]}|{jogo["id"]}|{chaves[0]}',
            "casa": casa["nome"],
            "jogo_id": jogo["id"],
            "jogo": f"{casa_t} x {fora_t}",
            "liga": (jogo.get("competition") or "").strip(),
            "pais": (jogo.get("country") or "").strip(),
            "inicio_iso": jogo.get("start", ""),
            "inicio": hora_local(jogo.get("start", "")),
            "esporte_cod": esporte,
            "esporte": ESPORTES.get(esporte, esporte.capitalize()),
            "mercado": mer.get("name", ""),
            "mercado_cat": categoria_mercado(cod_mercado, mer.get("name", "")),
            "selecao": nome_sel,
            "canon": canon_jogada7(chaves[0]),
            "selo": None,
            "so_novatos": False,        # a Jogada7 não tem esse tipo de oferta
            "normal": normal,
            "turbinada": turbinada,
            "percent": round(pct) if pct == int(pct) else pct,
            "max_aposta": b.get("maxStake"),
            "n_selecoes": len(chaves),
            "so_simples": not b.get("multiples"),
            "apostadores": b.get("bettors"),
            "apost_tipo": "apostadores",
            "fim_ms": b.get("endsAt"),
            "link": casa["link_jogo"].format(id=jogo["id"]),
        })
    return ofertas, ignoradas


# ----------------------------------------------------------------------------
# Comparação entre casas (mesma aposta em casas diferentes)
# ----------------------------------------------------------------------------
TIME_IGNORAR = {"fc", "cf", "sc", "ac", "afc", "cd", "ud", "sk", "fk", "as", "de", "da", "do",
                "del", "la", "el", "club", "clube"}
CANON_JOGADA7 = {"1x2", "total_goals", "btts", "team_total_home", "team_total_away"}


def sem_acento(t):
    t = unicodedata.normalize("NFKD", t or "")
    return "".join(c for c in t if not unicodedata.combining(c)).lower()


def tokens_time(nome):
    t = re.sub(r"[^a-z0-9]+", " ", sem_acento(nome)).split()
    return [x for x in t if x not in TIME_IGNORAR] or t


def token_igual(x, y):
    return x == y or (min(len(x), len(y)) >= 3 and (x.startswith(y) or y.startswith(x)))


def times_parecidos(a, b):
    """Nomes de time "quase iguais" (Man United = Manchester United, PSG = Paris Saint-Germain)."""
    ta, tb = tokens_time(a), tokens_time(b)
    if not ta or not tb:
        return False
    if set(ta) == set(tb):
        return True
    menor, maior = (ta, tb) if len(ta) <= len(tb) else (tb, ta)
    if len(maior) >= 2 and len(menor) == 1 and "".join(x[0] for x in maior) == menor[0]:
        return True                                      # sigla: PSG
    if sum(len(x) for x in menor) >= 4 and all(any(token_igual(x, y) for y in maior) for x in menor):
        return True
    return difflib.SequenceMatcher(None, " ".join(ta), " ".join(tb)).ratio() >= 0.86


def iso_ts(iso):
    try:
        return datetime.fromisoformat(iso.replace("Z", "+00:00")).timestamp()
    except Exception:
        return None


def mesmo_jogo(a, b):
    if a.get("esporte_cod") != b.get("esporte_cod"):
        return False
    ta, tb = iso_ts(a.get("inicio_iso", "")), iso_ts(b.get("inicio_iso", ""))
    if ta is not None and tb is not None and abs(ta - tb) > 45 * 60:
        return False
    pa, pb = a["jogo"].split(" x ", 1), b["jogo"].split(" x ", 1)
    if len(pa) != 2 or len(pb) != 2:
        return a["jogo"].lower() == b["jogo"].lower()
    return times_parecidos(pa[0], pb[0]) and times_parecidos(pa[1], pb[1])


def mesma_aposta(a, b):
    """Mesma seleção, do mesmo jogo, em casas diferentes (só para mercados que sabemos comparar)."""
    return (a["casa"] != b["casa"] and bool(a.get("canon")) and a.get("canon") == b.get("canon")
            and mesmo_jogo(a, b))


def linha_canon(txt):
    try:
        return f"{float(str(txt).replace(',', '.')):g}"
    except ValueError:
        return ""


def canon_jogada7(chave):
    p = (chave.split("|") + ["", "", "", ""])[:4]
    if p[1] not in CANON_JOGADA7:
        return None
    return f"{p[1]}|{p[2]}|{linha_canon(p[3]) if p[3] else ''}"


PREFIXOS_JOGADOR = ("jogador marcar ou dar assistencia", "chutes a gol", "chutes no alvo", "chutes",
                    "marcador", "jogador", "faltas", "cartoes", "assistencias", "passes", "desarmes",
                    "defesas do goleiro")


def categoria_velvet(mercado, times=()):
    n = sem_acento(mercado).strip()
    for t in times:                                   # tira o nome do time: "Ajax - Total de gols" -> "time - ..."
        tn = sem_acento(t).strip()
        if len(tn) >= 3 and tn in n:
            n = n.replace(tn, "time")
    n = re.sub(r"^[12] (?=[a-z])", "time ", n)
    if re.match(r"^time - total de gols$", n):
        return "team_total"
    for pref in PREFIXOS_JOGADOR:                     # mercados de jogador: um grupo só, sem o nome
        if n.startswith(pref + " ") or n == pref:
            return re.sub(r"[^a-z0-9]+", "_", pref).strip("_")
    if any(x in n for x in ("resultado correto", "resultado exato", "placar")):
        return "correct_score"
    if n == "vencedor do encontro":
        return "1x2"
    if n == "total de gols":
        return "total_goals"
    if re.match(r"^[12] - total de gols$", n):
        return "team_total"
    if n == "ambas equipes marcam":
        return "btts"
    if n == "chance dupla":
        return "double_chance"
    if "handicap" in n:
        return "asian_handicap"
    n = re.sub(r"\(.*?\)", "", n).strip()
    if n.startswith("marcador"):
        return "marcador"
    return re.sub(r"[^a-z0-9]+", "_", n).strip("_")[:40] or "outros"


def canon_velvet(mercado, rotulo):
    n, r = sem_acento(mercado).strip(), sem_acento(rotulo).strip()
    if n == "vencedor do encontro":
        d = {"1": "home", "empate": "draw", "2": "away"}.get(r)
        return f"1x2|{d}|" if d else None
    if n == "ambas equipes marcam":
        d = {"sim": "yes", "nao": "no"}.get(r)
        return f"btts|{d}|" if d else None
    m = re.match(r"^(mais|menos) de ([\d.,]+)$", r)
    if m:
        lado = "over" if m.group(1) == "mais" else "under"
        if n == "total de gols":
            return f"total_goals|{lado}|{linha_canon(m.group(2))}"
        t = re.match(r"^([12]) - total de gols$", n)
        if t:
            time_ = "home" if t.group(1) == "1" else "away"
            return f"team_total_{time_}|{lado}|{linha_canon(m.group(2))}"
    return None


def canon_altenar(x, leg):
    """Como canon_velvet, mas também entende 'Vencedor do encontro' escrito com o nome do time."""
    c = canon_velvet(leg.get("market", ""), leg.get("label", ""))
    if c is None and sem_acento(leg.get("market", "")).strip() == "vencedor do encontro":
        times = [sem_acento(t.get("name", "")).strip() for t in (x.get("teams") or [])]
        r = sem_acento(leg.get("label", "")).strip()
        if len(times) == 2 and r:
            if r == times[0]:
                return "1x2|home|"
            if r == times[1]:
                return "1x2|away|"
    return c


# ----------------------------------------------------------------------------
# Leitura da Velvet e das outras casas Altenar (Play99, BR365, Betou)
# ----------------------------------------------------------------------------
def interpretar_velvet_evento(dados, casa, evento_id):
    """Super Odds de UM jogo: /promotions?eventId=<id>"""
    ofertas, ignoradas = [], 0
    for x in dados.get("data", []):
        sels = (x.get("action") or {}).get("selections") or []
        legs = x.get("legs") or []
        if not sels or not legs or not x.get("price"):
            ignoradas += 1
            continue
        s0 = sels[0]
        ev = s0.get("event") or {}
        odd = s0.get("odd") or {}
        info = odd.get("boostInfo") or {}
        turbinada = float(x["price"])
        base = x.get("basePrice") or odd.get("preBoostedPrice")
        sem_normal = not base
        normal = float(base) if base else turbinada
        pct = 0.0 if sem_normal else round((turbinada / normal - 1) * 100, 1)
        limite = info.get("betsLimit") or x.get("betsLimit") or None
        if not isinstance(limite, (int, float)) or limite <= 0:
            limite = None

        esporte = sem_acento((s0.get("sport") or {}).get("name", "")).replace(" ", "_")
        esporte = APELIDO_ESPORTE.get(esporte, esporte)
        mercados = list(dict.fromkeys(l.get("market", "") for l in legs))
        n = len(legs)
        fim = iso_ts(x.get("endsAt") or "")
        ofertas.append({
            "id": f'{casa["nome"]}|{evento_id}|{x["id"]}',
            "casa": casa["nome"],
            "jogo_id": evento_id,
            "jogo": (x.get("title") or "").replace(" vs. ", " x "),
            "liga": (x.get("subtitle") or (s0.get("championship") or {}).get("name", "")).strip(),
            "pais": ((s0.get("category") or {}).get("name") or "").strip(),
            "inicio_iso": x.get("startsAt", ""),
            "inicio": hora_local(x.get("startsAt", "")),
            "esporte_cod": esporte,
            "esporte": ESPORTES.get(esporte, esporte.replace("_", " ").capitalize()),
            "mercado": " + ".join(mercados),
            "mercado_cat": categoria_velvet(mercados[0], [t.get("name", "") for t in (x.get("teams") or [])]) if n == 1 else "combinada",
            "selecao": " + ".join(l.get("label", "") for l in legs),
            "canon": canon_altenar(x, legs[0]) if n == 1 else None,
            "selo": x.get("badge"),
            "so_novatos": bool(info.get("isWelcome")),
            "sem_normal": sem_normal,
            "normal": normal,
            "turbinada": turbinada,
            "percent": pct,
            "max_aposta": limite,
            "n_selecoes": n,
            "so_simples": None,         # a Velvet não informa se vale em múltipla
            "apostadores": None,
            "apost_tipo": "contador",
            "fim_ms": int(fim * 1000) if fim else None,
            "link": casa["link_jogo"].format(id=evento_id, sport=ev.get("sportId", 66)),
        })
    return ofertas, ignoradas


LEITOR = {}   # estado interno do leitor de cada casa (jogos já lidos etc.)


def aplicar_contador(pagina_web, casa, ofertas, st):
    """Contador público de apostas de cada oferta (endereço que o próprio site usa).
    Se falhar, o aviso sai normalmente, só sem esse número."""
    url = casa.get("contador_url")
    if not url or not ofertas:
        return
    try:
        ids = [int(o["id"].rsplit("|", 1)[-1]) for o in ofertas if o["id"].rsplit("|", 1)[-1].isdigit()]
        corpo = {"culture": "pt-BR", "timezoneOffset": 180,
                 "integration": casa.get("integracao") or casa.get("integracao_contador"),
                 "deviceType": 1, "numFormat": "pt-BR", "countryCode": "BR", "itemIds": ids}
        r = pagina_web.evaluate(JS_POST, [url, corpo])
        cont = (r or {}).get("itemCounts") or {}
        for o in ofertas:
            v = cont.get(o["id"].rsplit("|", 1)[-1])
            o["apostadores"] = int(v) if isinstance(v, (int, float)) else None
    except Exception as ex:
        if not st.get("contador_avisado"):
            st["contador_avisado"] = True
            log(f'{casa["nome"]}: não consegui ler o contador de apostas ({type(ex).__name__}); sigo sem esse número.')


def ler_velvet(pagina_web, casa, st):
    """Lista leve de jogos com Super Odds + leitura de cada jogo em rodízio."""
    base, integ = casa["api"], casa.get("integracao")
    q_integ = f"integration={integ}" if integ else ""
    lista = pagina_web.evaluate(JS_BUSCAR, f"{base}/promotions/boosts" + (f"?{q_integ}" if q_integ else ""))
    ids = [str(k) for k in (lista.get("data") or {})]
    agora = time.time()
    eventos = st.setdefault("eventos", {})
    for k in [k for k in eventos if k not in ids]:
        del eventos[k]                                   # jogo saiu da lista
    novos = [i for i in ids if i not in eventos]
    antigos = sorted((i for i in ids if i in eventos), key=lambda i: eventos[i]["lido_em"])
    cota = max(1, -(-len(ids) * INTERVALO // VARREDURA_S))
    lote = novos + antigos[:max(0, cota - len(novos))]
    if lote:
        caminhos = [f"{base}/promotions?eventId={i}" + (f"&{q_integ}" if q_integ else "") for i in lote]
        res = pagina_web.evaluate(JS_LOTE, [caminhos, PARALELO])
        falhas = [r.get("erro", "?") for r in res if not r.get("ok")]
        for i, r in zip(lote, res):
            if r.get("ok"):
                of, ign = interpretar_velvet_evento(r["dados"], casa, i)
                eventos[i] = {"ofertas": of, "ignoradas": ign, "lido_em": agora}
        if falhas and (len(falhas) == len(lote) or not st.get("inicial_ok")):
            # não deixa a 1ª leitura "completar" com jogos faltando (senão viraria aviso falso depois)
            raise RuntimeError(f"{len(falhas)} jogo(s) sem resposta ({falhas[0][:60]})")
    st["inicial_ok"] = True
    ofertas = [o for e in eventos.values() for o in e["ofertas"]]
    aplicar_contador(pagina_web, casa, ofertas, st)
    return ofertas, sum(e["ignoradas"] for e in eventos.values())


def ler_casa(pagina_web, casa):
    if casa.get("tipo") == "velvet":
        return ler_velvet(pagina_web, casa, LEITOR.setdefault(casa["nome"], {}))
    dados = pagina_web.evaluate(JS_BUSCAR, casa["api"])
    return interpretar_jogada7(dados, casa)


# ----------------------------------------------------------------------------
# Memória e decisão de quem é "novo"
# ----------------------------------------------------------------------------
def novo_estado(agora, casas):
    salvo = carregar_json(ARQ_ESTADO, {})
    recente = agora - salvo.get("salvo_em", 0) < MEMORIA_RECENTE
    # casas que já tiveram uma 1ª leitura (casa nova entra em silêncio, sem inundar o Telegram)
    vistas = set(salvo.get("casas_vistas") or {k.split("|")[0] for k in salvo.get("conhecidas", {})})
    return {
        "conhecidas": salvo.get("conhecidas", {}) if recente else {},
        "enviados": salvo.get("enviados", {}),
        "ultimas": {},                       # id -> oferta (só na memória)
        "saidas": salvo.get("saidas", []),   # ofertas que saíram do site
        "dia": salvo.get("dia", {}),         # contadores do dia
        "resumo_data": salvo.get("resumo_data", ""),
        # casas cuja 1ª leitura é só "para conhecer" (não avisa nada)
        "baseline": {c["nome"] for c in casas if not recente or c["nome"] not in vistas},
        "casas_vistas": vistas,
        "grupos": salvo.get("grupos", []),   # avisos já enviados (para juntar casas no mesmo aviso)
        "pendentes": {},
    }


def guardar_estado(estado, agora):
    enviados = {k: v for k, v in estado["enviados"].items() if agora - v < REPETIR_APOS}
    estado["enviados"] = enviados
    with trava:
        salvar_json(ARQ_ESTADO, {"conhecidas": estado["conhecidas"], "enviados": enviados,
                                 "saidas": estado["saidas"][-300:], "dia": estado["dia"],
                                 "resumo_data": estado["resumo_data"], "salvo_em": agora,
                                 "casas_vistas": sorted(estado["casas_vistas"]),
                                 "grupos": estado["grupos"][-100:]})


def contar(estado, campo, n=1):
    hoje = agora_br().strftime("%Y-%m-%d")
    d = estado["dia"]
    if d.get("data") != hoje:
        d.clear()
        d.update({"data": hoje, "novas": 0, "avisadas": 0})
    d[campo] = d.get(campo, 0) + n


def processar(estado, casa, ofertas, agora):
    """Atualiza a memória e devolve as Super Odds que precisam de aviso agora.

    Regras:
      - só avisa Super Odd NOVA (que não estava na leitura anterior);
      - a primeira leitura (sem memória recente) não avisa nada;
      - se a mesma Super Odd voltar em menos de 12 h com a MESMA odd, não repete;
      - se a odd turbinada for diferente, avisa de novo.
    """
    atuais = {o["id"]: o for o in ofertas}
    conhecidas = estado["conhecidas"]
    primeira = casa in estado["baseline"]

    for id_, o in atuais.items():
        if id_ not in conhecidas and not primeira:
            estado["pendentes"][id_] = o
            contar(estado, "novas")
        conhecidas[id_] = agora

    prefixo = casa + "|"
    for id_ in [i for i in conhecidas if i.startswith(prefixo) and i not in atuais]:
        del conhecidas[id_]                    # saiu do ar
        anterior = estado["ultimas"].pop(id_, None)
        if anterior:
            estado["saidas"].append(dict(anterior, saiu_em=agora))
    estado["ultimas"].update(atuais)
    estado["saidas"] = estado["saidas"][-300:]
    for id_ in [i for i in estado["pendentes"] if i.startswith(prefixo) and i not in atuais]:
        del estado["pendentes"][id_]           # saiu antes de conseguirmos avisar
    estado["baseline"].discard(casa)
    estado["casas_vistas"].add(casa)

    a_avisar = []
    for id_, o in list(estado["pendentes"].items()):
        if not id_.startswith(prefixo):
            continue
        chave = f'{id_}|{o["turbinada"]}'
        if agora - estado["enviados"].get(chave, 0) < REPETIR_APOS:
            del estado["pendentes"][id_]       # repetida, não avisa
        else:
            a_avisar.append((chave, o))
    return a_avisar


# ----------------------------------------------------------------------------
# Mensagens
# ----------------------------------------------------------------------------
def fmt_apostadores(x):
    n = x.get("apostadores")
    if n is None:
        return ""
    txt = f"{int(n):,}".replace(",", ".")
    if x.get("apost_tipo") == "contador":
        return f"👥 {txt} (contador do site)"
    return f"👥 {txt} apostador" + ("" if int(n) == 1 else "es")


def montar_mensagem_grupo(ofertas):
    """Mensagem do Telegram: 1 casa (formato normal) ou várias casas na mesma aposta."""
    e = html.escape
    ofertas = sorted(ofertas, key=lambda x: -x["turbinada"])
    o = ofertas[0]                                       # a de maior odd turbinada
    varias = len(ofertas) > 1
    emoji = EMOJI_ESPORTE.get(o["esporte_cod"], "🎯")
    liga = e(o["liga"]) + (f' ({e(o["pais"])})' if o["pais"] else "")
    casas = " + ".join(e(x["casa"]) for x in ofertas)
    linhas = [f'🔥 <b>Nova Super Odd · {casas}</b>']
    if o.get("selo") and o["selo"] != "Odds Turbinadas":
        linhas.append(f'🏅 <b>{e(o["selo"])}</b>')
    linhas += [
        f'{emoji} {e(o["esporte"])} · {liga}',
        f'<b>{e(o["jogo"])}</b>',
        f'🕒 {e(o["inicio"])}',
        f'📌 {e(o["mercado"])} — {e(o["selecao"])}',
    ]
    for i, x in enumerate(ofertas):
        estrela = " ⭐" if varias and i == 0 else ""
        nome = f'{e(x["casa"])}: ' if varias else ""
        if x.get("sem_normal"):
            linhas.append(f'💰 {nome}odd turbinada <b>{fmt_odd(x["turbinada"])}</b> (odd normal não informada){estrela}')
        else:
            linhas.append(f'💰 {nome}<s>{fmt_odd(x["normal"])}</s> ➜ <b>{fmt_odd(x["turbinada"])}</b> '
                          f'(+{x["percent"]:g}%){estrela}')
    if varias:
        extras = []
        for x in ofertas:
            maximo = f'R$ {x["max_aposta"]:g}'.replace(".", ",") if x["max_aposta"] else "sem limite informado"
            ap = fmt_apostadores(x)
            extras.append(f'{e(x["casa"])}: máx. {maximo}' + (f' · {ap}' if ap else ''))
        linhas.extend(extras)
    else:
        maximo = f'R$ {o["max_aposta"]:g}'.replace(".", ",") if o["max_aposta"] else "—"
        tipo = {True: " · só aposta simples", False: " · simples ou múltipla"}.get(o["so_simples"], "")
        linhas.append(f'Máx. {maximo}{tipo}')
        if fmt_apostadores(o):
            linhas.append(fmt_apostadores(o))
    linhas.append('<i>+18 · Jogue com responsabilidade.</i>')
    botoes = {"inline_keyboard": [[{"text": f'Abrir na {x["casa"]}', "url": x["link"]}
                                   for x in ofertas]]}
    return "\n".join(linhas), botoes


def montar_mensagem(o):
    return montar_mensagem_grupo([o])


def enviar_oferta(cfg, o):
    texto, botoes = montar_mensagem(o)
    tg(cfg["token"], "sendMessage", {
        "chat_id": cfg["chat_id"], "text": texto, "parse_mode": "HTML",
        "reply_markup": botoes, "disable_web_page_preview": True})


def avisar(cfg, estado, o, agora):
    """Manda o aviso de uma Super Odd nova.

    Se a MESMA aposta já foi avisada por outra casa (nas últimas 12 h), edita aquele aviso
    acrescentando esta casa; se já está no ar em outra casa, manda um aviso só com as duas.
    Devolve o que foi feito: "novo" ou "atualizado".
    """
    grupos = estado["grupos"]
    grupos[:] = [g for g in grupos if agora - g["ts"] < REPETIR_APOS]
    g = next((g for g in grupos if any(mesma_aposta(o, m) for m in g["ofertas"].values())), None)
    if g and o["casa"] in g["ofertas"]:
        grupos.remove(g)          # a mesma casa de novo (odd diferente): aviso novo
        g = None

    def mandar(g):
        texto, botoes = montar_mensagem_grupo(list(g["ofertas"].values()))
        dados = {"chat_id": cfg["chat_id"], "text": texto, "parse_mode": "HTML",
                 "reply_markup": botoes, "disable_web_page_preview": True}
        g["msg_id"] = tg(cfg["token"], "sendMessage", dados).get("message_id")

    if g:
        g["ofertas"][o["casa"]] = o
        if g.get("msg_id"):
            texto, botoes = montar_mensagem_grupo(list(g["ofertas"].values()))
            try:
                tg(cfg["token"], "editMessageText", {
                    "chat_id": cfg["chat_id"], "message_id": g["msg_id"], "text": texto,
                    "parse_mode": "HTML", "reply_markup": botoes, "disable_web_page_preview": True})
                return "atualizado"
            except Exception:
                pass              # não deu para editar: manda um aviso novo, completo
        mandar(g)
        return "novo"

    ofertas = {o["casa"]: o}
    for m in estado["ultimas"].values():          # a mesma aposta já no ar em outra casa
        if m["casa"] not in ofertas and mesma_aposta(o, m):
            ofertas[m["casa"]] = m
    g = {"ts": agora, "msg_id": None, "ofertas": ofertas}
    mandar(g)
    grupos.append(g)
    return "novo"


def enviar_texto(cfg, texto):
    try:
        tg(cfg["token"], "sendMessage", {"chat_id": cfg["chat_id"], "text": texto})
        return True
    except Exception as ex:
        log(f"Não consegui falar com o Telegram ({type(ex).__name__}).")
        return False


# ----------------------------------------------------------------------------
# Resumo, filtros e comandos do Telegram
# ----------------------------------------------------------------------------
def montar_resumo():
    f = get_filtros()
    hoje = agora_br().date()
    with trava:
        ofertas = list(painel["ofertas"].values())
        dia = dict(ESTADO["dia"]) if ESTADO else {}
    if dia.get("data") != hoje.strftime("%Y-%m-%d"):
        dia = {"novas": 0, "avisadas": 0}
    passam = [o for o in ofertas if not motivo_filtro(o, f, hoje)]
    de_hoje = {sem_acento(o["jogo"]) for o in passam if data_jogo(o) == hoje}
    top = sorted(passam, key=lambda o: (-o["percent"], o["inicio_iso"]))[:5]
    e = html.escape
    linhas = [f"📊 <b>Resumo do dia — {hoje:%d/%m}</b>", "",
              f"• No ar agora: {len(ofertas)} ({len(passam)} passam nos filtros, "
              f"{len(ofertas) - len(passam)} filtradas)",
              f"• Super Odds novas vistas hoje: {dia.get('novas', 0)}",
              f"• Avisos enviados hoje: {dia.get('avisadas', 0)}",
              f"• Jogos de hoje com Super Odd: {len(de_hoje)}"]
    if top:
        linhas += ["", "<b>Maiores aumentos no ar:</b>"]
        for i, o in enumerate(top, 1):
            linhas.append(f'{i}. {e(o["jogo"])} — {e(o["selecao"])}: '
                          f'{fmt_odd(o["normal"])} ➜ <b>{fmt_odd(o["turbinada"])}</b> (+{o["percent"]:g}%) · {e(o["casa"])}')
    return "\n".join(linhas)


def texto_ajuda():
    return ("🤖 <b>Radar de Super Odds</b>\n"
            "Eu aviso aqui quando aparece uma Super Odd nova.\n\n"
            "/filtros — escolher o que vale avisar\n"
            "/resumo — resumo do dia\n"
            "/ajuda — esta mensagem\n\n"
            "Resumo automático todo dia às 23h.\n"
            "Painel no PC: http://localhost:8787\n\n"
            "<i>Obs.: a Jogada7 não tem ofertas “só para novos jogadores”; "
            "esse filtro vale para as próximas casas.</i>")


def esportes_disponiveis():
    cods = ["soccer", "basketball", "american_football"]
    with trava:
        for o in painel["ofertas"].values():
            if o["esporte_cod"] not in cods:
                cods.append(o["esporte_cod"])
    return cods


def texto_filtros():
    f = get_filtros()
    onoff = lambda b: "✅ ligado" if b else "⬜ desligado"
    esp = ", ".join(ESPORTES.get(c, c) for c in f["esportes"]) or "nenhum"
    bloq = ", ".join(nome_categoria(c) for c in f["mercados_bloqueados"]) or "nenhum"
    duplas = f"só com aumento acima de {f['dupla_min_pct']:g}%" if f["permitir_duplas"] else "bloqueadas"
    dias = "só hoje" if f["dias_a_frente"] == 0 else f"hoje e até {f['dias_a_frente']} dia(s) à frente"
    return ("⚙️ <b>Filtros</b> (toque nos botões para mudar)\n\n"
            "• Apostas simples: sempre\n"
            f"• Duplas: {duplas}\n"
            f"• Jogos: {dias}\n"
            f"• Esportes: {esp}\n"
            f"• Mercados bloqueados: {bloq}\n"
            f"• Aumento mínimo: {f['boost_minimo']:g}%\n"
            f"• Ignorar “só para novos jogadores”: {onoff(f['ignorar_novos'])}")


def teclado_filtros():
    f = get_filtros()
    marca = lambda b: "✅" if b else "⬜"
    linhas = [
        [{"text": f"{marca(f['permitir_duplas'])} Duplas", "callback_data": "f|duplas"},
         {"text": f"Dupla acima de {f['dupla_min_pct']:g}%", "callback_data": "f|duplapct"}],
        [{"text": "📅 Só hoje" if f["dias_a_frente"] == 0 else f"📅 Hoje + {f['dias_a_frente']} dia(s)",
          "callback_data": "f|dias"}],
    ]
    esp = [{"text": f"{EMOJI_ESPORTE.get(c, '🎯')} {ESPORTES.get(c, c)} {marca(c in f['esportes'])}",
            "callback_data": f"f|esp|{c}"} for c in esportes_disponiveis()]
    linhas += [esp[i:i + 2] for i in range(0, len(esp), 2)]
    linhas.append([{"text": f"🚫 Mercados bloqueados ({len(f['mercados_bloqueados'])}) ›",
                    "callback_data": "f|merp|0"}])
    linhas.append([{"text": "−5%", "callback_data": "f|min|-5"},
                   {"text": f"Aumento mín. {f['boost_minimo']:g}%", "callback_data": "f|nada"},
                   {"text": "+5%", "callback_data": "f|min|+5"}])
    linhas.append([{"text": f"{marca(f['ignorar_novos'])} Ignorar “só novos jogadores”",
                    "callback_data": "f|novos"}])
    linhas.append([{"text": "Fechar", "callback_data": "f|fechar"}])
    return {"inline_keyboard": linhas}


POR_PAGINA = 10


def lista_mercados():
    """Fixos primeiro; depois os que aparecem nas casas (mais comuns antes) e os já bloqueados."""
    cats = list(MERCADOS)
    cont = {}
    with trava:
        for o in painel["ofertas"].values():
            c = o["mercado_cat"]
            if c not in cats and c != "combinada":
                cont[c] = cont.get(c, 0) + 1
    cats += sorted(cont, key=lambda c: (-cont[c], c))
    for c in get_filtros()["mercados_bloqueados"]:
        if c not in cats:
            cats.append(c)
    return cats


def tela_mercados(pagina):
    f = get_filtros()
    cats = lista_mercados()
    total = max(1, -(-len(cats) // POR_PAGINA))
    pagina = max(0, min(pagina, total - 1))
    fatia = cats[pagina * POR_PAGINA:(pagina + 1) * POR_PAGINA]
    texto = (f"🚫 <b>Mercados</b> (página {pagina + 1}/{total})\n"
             "Toque para bloquear (🚫) ou liberar (✅) um mercado.\n"
             "Mercados de jogador (chutes, marcador...) ficam juntos num grupo só.")
    bt = [{"text": ("🚫 " if c in f["mercados_bloqueados"] else "✅ ") + nome_categoria(c)[:28],
           "callback_data": f"f|mer|{c}|{pagina}"} for c in fatia]
    linhas = [bt[i:i + 2] for i in range(0, len(bt), 2)]
    nav = []
    if pagina > 0:
        nav.append({"text": "◀ Anterior", "callback_data": f"f|merp|{pagina - 1}"})
    if pagina < total - 1:
        nav.append({"text": "Próxima ▶", "callback_data": f"f|merp|{pagina + 1}"})
    if nav:
        linhas.append(nav)
    linhas.append([{"text": "‹ Voltar aos filtros", "callback_data": "f|home"}])
    return texto, {"inline_keyboard": linhas}


def proximo(opcoes, atual):
    for x in opcoes:
        if x > atual:
            return x
    return opcoes[0]


def alternar(lista, item):
    if item in lista:
        lista.remove(item)
    else:
        lista.append(item)


def aplicar_botao(partes):
    """partes = ['duplas'] | ['duplapct'] | ['dias'] | ['esp','soccer'] | ['mer','correct_score'] | ['min','+5'] | ['novos']"""
    with trava:
        acao = partes[0]
        if acao == "duplas":
            FILTROS["permitir_duplas"] = not FILTROS["permitir_duplas"]
        elif acao == "duplapct":
            FILTROS["dupla_min_pct"] = proximo(OPCOES_DUPLA, FILTROS["dupla_min_pct"])
        elif acao == "dias":
            FILTROS["dias_a_frente"] = proximo(OPCOES_DIAS, FILTROS["dias_a_frente"])
        elif acao == "esp" and len(partes) > 1:
            alternar(FILTROS["esportes"], partes[1])
        elif acao == "mer" and len(partes) > 1:
            alternar(FILTROS["mercados_bloqueados"], partes[1])
        elif acao == "min" and len(partes) > 1:
            novo = FILTROS["boost_minimo"] + (5 if partes[1] == "+5" else -5)
            FILTROS["boost_minimo"] = max(0, min(100, novo))
        elif acao == "novos":
            FILTROS["ignorar_novos"] = not FILTROS["ignorar_novos"]
        else:
            return
    salvar_filtros()


def enviar_filtros(cfg):
    tg(cfg["token"], "sendMessage", {"chat_id": cfg["chat_id"], "text": texto_filtros(),
                                     "parse_mode": "HTML", "reply_markup": teclado_filtros()})


def enviar_html(cfg, texto):
    tg(cfg["token"], "sendMessage", {"chat_id": cfg["chat_id"], "text": texto,
                                     "parse_mode": "HTML", "disable_web_page_preview": True})


def tratar_update(cfg, u):
    cq = u.get("callback_query")
    if cq:
        msg = cq.get("message") or {}
        if (msg.get("chat") or {}).get("id") != cfg["chat_id"]:
            return                                   # ignora quem não é você
        partes = (cq.get("data") or "").split("|")
        try:
            tg(cfg["token"], "answerCallbackQuery", {"callback_query_id": cq["id"]})
        except Exception:
            pass
        if partes[:1] != ["f"]:
            return
        if partes[1:2] == ["fechar"]:
            try:
                tg(cfg["token"], "deleteMessage", {"chat_id": cfg["chat_id"],
                                                   "message_id": msg["message_id"]})
            except Exception:
                pass
            return
        aplicar_botao(partes[1:])
        acao = partes[1] if len(partes) > 1 else ""
        pag = 0
        try:
            if acao == "merp":
                pag = int(partes[2])
            elif acao == "mer":
                pag = int(partes[3])
        except Exception:
            pag = 0
        if acao in ("merp", "mer"):
            texto_novo, teclado_novo = tela_mercados(pag)
        else:
            texto_novo, teclado_novo = texto_filtros(), teclado_filtros()
        try:
            tg(cfg["token"], "editMessageText", {
                "chat_id": cfg["chat_id"], "message_id": msg["message_id"],
                "text": texto_novo, "parse_mode": "HTML",
                "reply_markup": teclado_novo})
        except Exception:
            pass                                      # "mensagem não mudou" é normal
        return

    m = u.get("message") or {}
    if (m.get("chat") or {}).get("id") != cfg["chat_id"]:
        return
    if time.time() - m.get("date", 0) > 300:
        return                                        # mensagem antiga (programa estava fechado)
    comando = (m.get("text") or "").split()[0].split("@")[0].lower() if m.get("text") else ""
    if comando == "/filtros":
        enviar_filtros(cfg)
    elif comando == "/resumo":
        enviar_html(cfg, montar_resumo())
    elif comando in ("/ajuda", "/start", "/help"):
        enviar_html(cfg, texto_ajuda())


def ouvir_telegram(cfg):
    offset = None
    while True:
        try:
            pedido = {"timeout": 25, "allowed_updates": ["message", "callback_query"]}
            if offset is not None:
                pedido["offset"] = offset
            for u in tg(cfg["token"], "getUpdates", pedido, timeout=40):
                offset = u["update_id"] + 1
                try:
                    tratar_update(cfg, u)
                except Exception as ex:
                    log(f"Erro ao tratar comando do Telegram ({type(ex).__name__}: {str(ex)[:150]}).")
        except urllib.error.HTTPError as ex:
            if ex.code == 409:
                log("Aviso: outro Radar parece estar aberto (conflito no Telegram). Feche o outro.")
                time.sleep(30)
            else:
                time.sleep(5)
        except Exception:
            time.sleep(5)


def checar_resumo(cfg, estado):
    """Resumo automático às 23h (uma vez por dia)."""
    agora = agora_br()
    hoje = agora.strftime("%Y-%m-%d")
    if agora.hour >= 23 and estado["resumo_data"] != hoje:
        try:
            enviar_html(cfg, montar_resumo())
            estado["resumo_data"] = hoje
            log("Resumo das 23h enviado.")
        except Exception as ex:
            log(f"Não consegui enviar o resumo ({type(ex).__name__}); tento de novo.")


# ----------------------------------------------------------------------------
# Painel no navegador
# ----------------------------------------------------------------------------
PAGINA = r"""<!doctype html><html lang="pt-BR"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Radar de Super Odds</title>
<style>
:root{--bg:#0d1117;--card:#151b24;--linha:#232c3a;--txt:#e6e9ee;--mudo:#8591a3;--verde:#3ddc84;--ambar:#ffb020;--azul:#5aa9ff;--verm:#ff6b6b}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--txt);font:15px system-ui,Segoe UI,sans-serif}
main{max-width:980px;margin:auto;padding:20px 16px 60px}
h1{font-size:1.25em;margin:0}small,.mudo{color:var(--mudo)}
.topo{display:flex;justify-content:space-between;align-items:center;gap:12px;flex-wrap:wrap}
.abas{display:flex;gap:8px;margin:18px 0;flex-wrap:wrap}
.abas button{background:var(--card);color:var(--mudo);border:1px solid var(--linha);padding:9px 14px;border-radius:999px;font:inherit;cursor:pointer}
.abas button.ativa{background:#1d2a3c;color:var(--txt);border-color:#34527a}
.abas b{margin-left:6px;color:var(--txt)}
.limpar{background:none;border:1px solid var(--linha);color:var(--mudo);padding:7px 12px;border-radius:8px;cursor:pointer;font:inherit}
.erro{background:#3a1d1d;border:1px solid #5a2a2a;padding:8px 12px;border-radius:8px;margin:8px 0}
.jogo{background:var(--card);border:1px solid var(--linha);border-radius:12px;margin-bottom:12px;overflow:hidden}
.jogo>header{padding:12px 14px;border-bottom:1px solid var(--linha);display:flex;flex-direction:column;gap:2px}
.jogo>header span{color:var(--mudo);font-size:.85em}
.sel{display:flex;justify-content:space-between;align-items:center;gap:12px;padding:10px 14px;border-bottom:1px solid var(--linha);flex-wrap:wrap}
.sel:last-child{border-bottom:0}
.nome small{display:block}
.casas{display:flex;gap:8px;flex-wrap:wrap}
.chip{display:flex;align-items:center;gap:8px;background:#0f141c;border:1px solid var(--linha);border-radius:10px;padding:6px 10px}
.logo{width:22px;height:22px;border-radius:6px;object-fit:contain}
.badge{width:22px;height:22px;border-radius:6px;display:inline-flex;align-items:center;justify-content:center;font-size:.65em;font-weight:700;color:#0d1117}
s{color:#6b7686}.super{color:var(--verde);font-size:1.25em;font-weight:700}
.pct{font-weight:700;font-size:.9em;padding:2px 7px;border-radius:6px}
.p0{background:#2a3140;color:#aab4c4}.p1{background:#16314f;color:var(--azul)}.p2{background:#12382a;color:var(--verde)}.p3{background:#463410;color:var(--ambar)}
.chip button{background:none;border:0;color:var(--mudo);cursor:pointer;font-size:1.05em;padding:2px 4px}
.chip a{color:var(--mudo);text-decoration:none}
.ok{color:var(--verde);font-size:.8em}
.motivo{width:100%;color:var(--verm);font-size:.85em}
.vazio{color:var(--mudo);text-align:center;padding:40px 0}
</style>
<main>
<div class="topo"><div><h1>Radar de Super Odds</h1><small id="status">carregando…</small></div>
<button class="limpar" onclick="limpar()">Limpar antigas</button></div>
<div id="erros"></div>
<div class="abas">
<button id="b-vao" onclick="aba('vao')">Vão pro Telegram<b id="n-vao">0</b></button>
<button id="b-fil" onclick="aba('fil')">Filtradas<b id="n-fil">0</b></button>
<button id="b-sai" onclick="aba('sai')">Saíram do site<b id="n-sai">0</b></button>
</div>
<div id="lista"></div>
<p class="mudo"><small>Só leitura. +18 · Jogue com responsabilidade.</small></p>
</main>
<script>
const $=s=>document.querySelector(s);
let dados=null,atual='vao',LISTA=[];
const esc=s=>String(s??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const odd=x=>Number(x).toFixed(2).replace('.',',');
const cor=p=>p>=30?'p3':p>=20?'p2':p>=10?'p1':'p0';
const EMO={soccer:'⚽',basketball:'🏀',tennis:'🎾',ice_hockey:'🏒',volleyball:'🏐',handball:'🤾',mma:'🥊'};
function corCasa(n){let h=0;for(const c of n)h=(h*31+c.charCodeAt(0))%360;return `hsl(${h} 70% 62%)`}
function falhaLogo(img){const n=img.dataset.c;const b=document.createElement('span');b.className='badge';
 b.style.background=corCasa(n);b.textContent=n.slice(0,2).toUpperCase();img.replaceWith(b)}
function aba(a){atual=a;for(const x of['vao','fil','sai'])$('#b-'+x).classList.toggle('ativa',x===a);render()}
function chip(o,i){
 const logo=`<img class="logo" data-c="${esc(o.casa)}" src="/logo/${encodeURIComponent(o.casa)}.png" onerror="falhaLogo(this)" alt="">`;
 return `<div class="chip" title="${esc(o.casa)}">${logo}<s>${odd(o.normal)}</s><span class="super">${odd(o.turbinada)}</span>
 <span class="pct ${cor(o.percent)}">+${o.percent}%</span>${o.apostadores!=null?`<span title="${o.apost_tipo==='contador'?'contador de apostas do site':'apostadores'}">👥${o.apostadores}</span>`:''}${o.avisada?'<span class="ok">✓ avisada</span>':''}
 <button title="Copiar aposta" onclick="copiar(${i})">⧉</button><a href="${esc(o.link)}" target="_blank" rel="noopener" title="Abrir no site">↗</a></div>`}
function render(){
 if(!dados)return;
 const vao=dados.ofertas.filter(o=>!o.motivo),fil=dados.ofertas.filter(o=>o.motivo),sai=dados.saidas;
 $('#n-vao').textContent=vao.length;$('#n-fil').textContent=fil.length;$('#n-sai').textContent=sai.length;
 LISTA=atual==='vao'?vao:atual==='fil'?fil:sai;
 const gr=new Map();
 LISTA.forEach((o,i)=>{const k=o.grupo_jogo!==undefined?'g'+o.grupo_jogo:(o.jogo+'|'+o.inicio_iso.slice(0,16)).toLowerCase();if(!gr.has(k))gr.set(k,[]);gr.get(k).push([o,i])});
 let h='';
 [...gr.values()].sort((a,b)=>a[0][0].inicio_iso.localeCompare(b[0][0].inicio_iso)).forEach(g=>{
  const o0=g[0][0];
  h+=`<section class="jogo"><header><b>${esc(o0.jogo)}</b><span>${EMO[o0.esporte_cod]||'🎯'} ${esc(o0.liga)} · ${esc(o0.inicio)}</span></header>`;
  const sels=new Map();g.forEach(([o,i])=>{const k=o.chave_sel||(o.mercado+'|'+o.selecao);if(!sels.has(k))sels.set(k,[]);sels.get(k).push([o,i])});
  sels.forEach(arr=>{const o=arr[0][0];
   h+=`<div class="sel"><div class="nome"><small>${esc(o.mercado)}</small>${esc(o.selecao)}</div><div class="casas">`;
   arr.forEach(([x,i])=>h+=chip(x,i));h+='</div>';
   if(atual==='fil')h+=`<div class="motivo">${esc(arr[0][0].motivo)}</div>`;
   if(atual==='sai'){const t=new Date(o.saiu_em*1000).toLocaleTimeString('pt-BR',{hour:'2-digit',minute:'2-digit'});h+=`<div class="mudo"><small>saiu às ${t}</small></div>`}
   h+='</div>'});
  h+='</section>'});
 $('#lista').innerHTML=h||'<p class="vazio">Nada aqui por enquanto.</p>';
 const q=dados.ultima_leitura?new Date(dados.ultima_leitura*1000).toLocaleTimeString('pt-BR'):'—';
 $('#status').textContent=`última leitura ${q}`;
 $('#erros').innerHTML=Object.entries(dados.erros).map(([c,m])=>`<div class="erro">Sem resposta de ${esc(c)}: ${esc(m)}</div>`).join('');
}
function copiar(i){const o=LISTA[i];
 const t=`${o.casa} · ${o.jogo} (${o.inicio})\n${o.mercado}: ${o.selecao}\nOdd ${odd(o.turbinada)} (normal ${odd(o.normal)}, +${o.percent}%)\n${o.link}`;
 const ok=()=>{$('#status').textContent='✓ aposta copiada'};
 if(navigator.clipboard&&window.isSecureContext)navigator.clipboard.writeText(t).then(ok);
 else{const a=document.createElement('textarea');a.value=t;document.body.appendChild(a);a.select();document.execCommand('copy');a.remove();ok()}}
async function limpar(){await fetch('/api/limpar',{method:'POST'});atualizar()}
async function atualizar(){try{const r=await fetch('/api/estado');dados=await r.json();render()}
 catch(e){$('#status').textContent='sem conexão com o programa'}}
aba('vao');atualizar();setInterval(atualizar,5000);
</script></html>"""


def estado_json():
    f = get_filtros()
    hoje = agora_br().date()
    agora = time.time()
    with trava:
        ofertas = [dict(o) for o in painel["ofertas"].values()]
        erros = dict(painel["erros"])
        leitura = painel["ultima_leitura"]
        enviados = dict(ESTADO["enviados"]) if ESTADO else {}
        saidas = [dict(x) for x in reversed(ESTADO["saidas"][-150:])] if ESTADO else []
    reps = []
    for o in sorted(ofertas + saidas, key=lambda x: x.get("inicio_iso", "")):
        for i, r in enumerate(reps):
            if mesmo_jogo(o, r):
                break
        else:
            reps.append(o)
            i = len(reps) - 1
        o["grupo_jogo"] = i
        o["chave_sel"] = o.get("canon") or f'{o["mercado"]}|{o["selecao"]}'
    for o in ofertas:
        o["motivo"] = motivo_filtro(o, f, hoje)
        o["avisada"] = agora - enviados.get(f'{o["id"]}|{o["turbinada"]}', 0) < REPETIR_APOS
    return {"ofertas": ofertas, "saidas": saidas, "erros": erros,
            "ultima_leitura": leitura, "filtros": f}


class Painel(BaseHTTPRequestHandler):
    def _enviar(self, corpo, tipo, codigo=200):
        self.send_response(codigo)
        self.send_header("Content-Type", tipo)
        self.send_header("Content-Length", str(len(corpo)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(corpo)

    def do_GET(self):
        caminho = self.path.split("?")[0]
        if caminho == "/":
            self._enviar(PAGINA.encode("utf-8"), "text/html; charset=utf-8")
        elif caminho == "/api/estado":
            self._enviar(json.dumps(estado_json(), ensure_ascii=False).encode("utf-8"),
                         "application/json; charset=utf-8")
        elif caminho.startswith("/logo/"):
            nome = "".join(ch for ch in Path(caminho).stem if ch.isalnum())
            arq = PASTA_LOGOS / f"{nome}.png"
            if nome and arq.is_file():
                self._enviar(arq.read_bytes(), "image/png")
            else:
                self._enviar(b"", "text/plain", 404)
        else:
            self._enviar(b"", "text/plain", 404)

    def do_POST(self):
        if self.path.split("?")[0] == "/api/limpar":
            with trava:
                if ESTADO:
                    ESTADO["saidas"].clear()
            self._enviar(b"{}", "application/json")
        else:
            self._enviar(b"", "text/plain", 404)

    def log_message(self, *args):
        pass


def iniciar_painel():
    try:
        porta = int(os.environ.get("PORT", PORTA_PAINEL))
        servidor = ThreadingHTTPServer(("0.0.0.0", porta), Painel)
    except OSError:
        log(f"Aviso: a porta {PORTA_PAINEL} está ocupada (outro Radar aberto?). Painel desligado.")
        return

    threading.Thread(target=servidor.serve_forever, daemon=True).start()
    log(f"Painel: http://localhost:{PORTA_PAINEL}")


# ----------------------------------------------------------------------------
# Laço principal
# ----------------------------------------------------------------------------
saude = {}   # casa -> {"ultimo_ok": ts, "alertado": bool}


def ciclo_casa(cfg, estado, casa, pagina_web):
    nome = casa["nome"]
    agora = time.time()
    try:
        ofertas, ignoradas = ler_casa(pagina_web, casa)
    except Exception as ex:
        with trava:
            painel["erros"][nome] = f"{type(ex).__name__}: {str(ex)[:120]}"
        s = saude[nome]
        if agora - s["ultimo_ok"] > LIMITE_SEM_RESPOSTA and not s["alertado"]:
            if enviar_texto(cfg, f"⚠️ {nome} parou de responder há mais de 1 minuto. "
                                 "Continuo tentando e aviso quando voltar."):
                s["alertado"] = True
        return False

    s = saude[nome]
    if s["alertado"]:
        enviar_texto(cfg, f"✅ {nome} voltou a responder.")
    s["ultimo_ok"], s["alertado"] = agora, False

    with trava:
        painel["erros"].pop(nome, None)
        for k in [k for k in painel["ofertas"] if k.startswith(nome + "|")]:
            del painel["ofertas"][k]
        painel["ofertas"].update({o["id"]: o for o in ofertas})
        painel["ultima_leitura"] = agora
    if ignoradas:
        log(f"{nome}: {ignoradas} oferta(s) em formato desconhecido foram ignoradas.")

    filtros = get_filtros()
    for chave, o in processar(estado, nome, ofertas, agora):
        motivo = motivo_filtro(o, filtros)
        if motivo:
            estado["pendentes"].pop(o["id"], None)
            log(f'Filtrada ({motivo}): {o["jogo"]} | {o["selecao"]}')
            continue
        try:
            feito = avisar(cfg, estado, o, agora)
        except Exception as ex:
            log(f"Falha ao avisar ({type(ex).__name__}); tento de novo no próximo ciclo.")
            continue                      # continua "pendente"
        estado["enviados"][chave] = agora
        estado["pendentes"].pop(o["id"], None)
        if feito == "novo":
            contar(estado, "avisadas")
        log(f'Aviso {"enviado" if feito == "novo" else "atualizado"} ({o["casa"]}): {o["jogo"]} | '
            f'{o["selecao"]} | {fmt_odd(o["normal"])} -> {fmt_odd(o["turbinada"])}')
    guardar_estado(estado, agora)
    return True


def sessao(cfg, estado):
    from playwright.sync_api import sync_playwright
    with sync_playwright() as p:
            navegador = p.chromium.launch(
        headless=not cfg.get("navegador_visivel", False),
        args=["--no-sandbox", "--disable-dev-shm-usage", "--disable-gpu", "--js-flags=--max-old-space-size=256"]
    )

        try:
            contexto = navegador.new_context(locale="pt-BR", viewport={"width": 1280, "height": 800})
            paginas, falhas = {}, {}
            for casa in CASAS:
                pg = contexto.new_page()
                try:
                    pg.goto(casa["site"], wait_until="domcontentloaded", timeout=60000)
                except Exception as ex:
                    log(f'{casa["nome"]}: demorou para abrir ({type(ex).__name__}); sigo tentando.')
                paginas[casa["nome"]], falhas[casa["nome"]] = pg, 0
            log("Monitorando. Para parar, feche esta janela ou aperte Ctrl+C.")

            while True:
                inicio = time.time()
                for casa in CASAS:
                    nome = casa["nome"]
                    if ciclo_casa(cfg, estado, casa, paginas[nome]):
                        falhas[nome] = 0
                        continue
                    falhas[nome] += 1
                    if falhas[nome] % 3 == 0:       # recarrega a página de vez em quando
                        try:
                            paginas[nome].goto(casa["site"], wait_until="domcontentloaded", timeout=60000)
                        except Exception:
                            pass
                    if falhas[nome] >= 30:          # ~5 min seguidos: recomeça o navegador
                        raise RuntimeError("muitas falhas seguidas")
                checar_resumo(cfg, estado)
                time.sleep(max(0.5, INTERVALO - (time.time() - inicio)))
        finally:
            navegador.close()


def testar_aviso(cfg):
    """Manda UM aviso de exemplo (com uma Super Odd real que já está no ar) e sai."""
    from playwright.sync_api import sync_playwright
    casa = CASAS[0]
    print(f'Lendo a {casa["nome"]} para montar o aviso de teste...')
    with sync_playwright() as p:
        navegador = p.chromium.launch(headless=not cfg.get("navegador_visivel", False))
        try:
            pg = navegador.new_context(locale="pt-BR").new_page()
            pg.goto(casa["site"], wait_until="domcontentloaded", timeout=60000)
            dados = pg.evaluate(JS_BUSCAR, casa["api"])
        finally:
            navegador.close()
    ofertas, _ = interpretar_jogada7(dados, casa)
    if not ofertas:
        print("Não há nenhuma Super Odd no ar agora para usar no teste.")
        return
    o = sorted(ofertas, key=lambda x: x["inicio_iso"])[0]
    texto, botoes = montar_mensagem(o)
    texto = "🧪 <b>TESTE</b> — exemplo com uma Super Odd que já estava no ar.\n\n" + texto
    tg(cfg["token"], "sendMessage", {
        "chat_id": cfg["chat_id"], "text": texto, "parse_mode": "HTML",
        "reply_markup": botoes, "disable_web_page_preview": True})
    print("Aviso de teste enviado! Veja o Telegram.")


def main():
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    DADOS.mkdir(parents=True, exist_ok=True)
    cfg = carregar_json(ARQ_CONFIG, None)
    if not cfg or not cfg.get("token") or not cfg.get("chat_id"):
        cfg = configurar()

    if "--teste" in sys.argv:
        testar_aviso(cfg)
        return

    global ESTADO
    with trava:
        FILTROS.clear()
        FILTROS.update(carregar_filtros())
    agora = time.time()
    estado = novo_estado(agora, CASAS)
    ESTADO = estado
    for casa in CASAS:
        saude[casa["nome"]] = {"ultimo_ok": agora, "alertado": False}
    iniciar_painel()
    threading.Thread(target=ouvir_telegram, args=(cfg,), daemon=True).start()
    if estado["baseline"]:
        log("Primeira leitura: vou só conhecer o que já está no ar, sem avisar.")

    while True:
        try:
            sessao(cfg, estado)
        except ImportError:
            print("O Playwright não está instalado. Apague o arquivo sistema\\dados\\instalado.txt "
                  "e abra o Iniciar.bat de novo.")
            sys.exit(2)
        except Exception as ex:
            log(f"O navegador parou ({type(ex).__name__}: {str(ex)[:100]}). Reabrindo em 15 s...")
            time.sleep(15)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\nRadar encerrado.")
        sys.exit(0)
