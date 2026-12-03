import asyncio
import json
import math
import os
import threading
import time
import traceback
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote

import requests
from pypresence import AioPresence, ActivityType, StatusDisplayType
from winrt.windows.media.control import (
    GlobalSystemMediaTransportControlsSessionManager as MediaManager,
    GlobalSystemMediaTransportControlsSessionPlaybackStatus as PlaybackStatus,
)

# ==============================================================================
# CONFIGURAÇÕES
# ==============================================================================
# As credenciais vêm de variáveis de ambiente ou de um "config.json" ao lado do
# script, nunca do próprio código. Exemplo de config.json:
#   {"SPOTIFY_CLIENT_ID": "...", "SPOTIFY_CLIENT_SECRET": "..."}
PASTA_SCRIPT = Path(__file__).resolve().parent
ARQUIVO_CONFIG = PASTA_SCRIPT / "config.json"
ARQUIVO_TOKEN_SPOTIFY = PASTA_SCRIPT / ".spotify_token_cache.json"


def _carregar_config() -> dict:
    try:
        return json.loads(ARQUIVO_CONFIG.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as e:
        print(f"[Aviso] Não foi possível ler {ARQUIVO_CONFIG.name}: {e}")
        return {}


_CONFIG = _carregar_config()


def _cfg(nome: str, padrao: str = "") -> str:
    return str(os.environ.get(nome) or _CONFIG.get(nome) or padrao).strip()


DISCORD_CLIENT_ID = _cfg("DISCORD_CLIENT_ID")
SPOTIFY_CLIENT_ID = _cfg("SPOTIFY_CLIENT_ID")
SPOTIFY_CLIENT_SECRET = _cfg("SPOTIFY_CLIENT_SECRET")

# Ordem de prioridade dos players no Windows SMTC ("amazon" e/ou "tidal")
PLAYERS_ALVO = ("tidal", "amazon")

# Asset de fallback enviado na aba Rich Presence > Art Assets do Discord Developer Portal
FALLBACK_IMAGE_KEY = "notfound_music_logo"

# Limite opcional para limpar sufixos longos apenas quando o título passa de N caracteres
# Defina None para nunca alterar o título original
MAX_CHARS_TITULO_LIMPO: int | None = None

# Botão "Ouvir no ..." no status. O Discord não mostra botões para você mesma,
# só para quem vê o seu perfil. Defina False para desativar.
MOSTRAR_BOTAO_OUVIR = True
LINKS_BUSCA_PLAYER = {
    "tidal": ("Ouvir no TIDAL", "https://listen.tidal.com/search?q={q}"),
    "amazon": ("Ouvir no Amazon Music", "https://music.amazon.com/search/{q}"),
}

INTERVALO_POLLING = 0.5      # segundos entre leituras do SMTC
TIMEOUT_HTTP = 5             # segundos por requisição
TTL_INFO_NAO_ENCONTRADA = 11  # tenta de novo após 10 min se não achou a faixa
MAX_ITENS_CACHE = 500

# Sessão HTTP reaproveitada (keep-alive): evita um handshake TLS por requisição
HTTP = requests.Session()


# ==============================================================================
# SPOTIFY + DEEZER (CAPAS E TOKEN)
# ==============================================================================
class SpotifyAuth:
    """Token do Spotify via Client Credentials, com cache em memória e em disco."""

    def __init__(self, client_id: str, client_secret: str, arquivo_cache: Path):
        self._client_id = client_id
        self._client_secret = client_secret
        self._arquivo = arquivo_cache
        self._token: str | None = None
        self._expira_em = 0.0
        self._lock = threading.Lock()
        self._carregar_disco()

    @property
    def configurado(self) -> bool:
        return bool(self._client_id and self._client_secret)

    def _carregar_disco(self) -> None:
        try:
            dados = json.loads(self._arquivo.read_text(encoding="utf-8"))
            self._token = dados.get("access_token")
            self._expira_em = float(dados.get("expires_at", 0.0))
        except (OSError, ValueError, TypeError):
            pass

    def _salvar_disco(self) -> None:
        try:
            self._arquivo.write_text(
                json.dumps({"access_token": self._token, "expires_at": self._expira_em}),
                encoding="utf-8",
            )
        except OSError:
            pass

    def token(self, forcar_renovacao: bool = False) -> str | None:
        if not self.configurado:
            return None

        with self._lock:
            agora = time.time()
            if not forcar_renovacao and self._token and agora < self._expira_em - 30:
                return self._token

            self._token, self._expira_em = None, 0.0
            try:
                resp = HTTP.post(
                    "https://accounts.spotify.com/api/token",
                    data={"grant_type": "client_credentials"},
                    auth=(self._client_id, self._client_secret),
                    timeout=TIMEOUT_HTTP,
                )
                resp.raise_for_status()
                dados = resp.json()
            except (requests.RequestException, ValueError) as e:
                print(f"[Spotify] Falha ao obter token: {e}")
                return None

            token = dados.get("access_token")
            if not token:
                return None
            self._token = token
            self._expira_em = agora + int(dados.get("expires_in", 3600))
            self._salvar_disco()
            return token


SPOTIFY = SpotifyAuth(SPOTIFY_CLIENT_ID, SPOTIFY_CLIENT_SECRET, ARQUIVO_TOKEN_SPOTIFY)


def _sem_aspas(texto: str) -> str:
    # Aspas no título quebram a sintaxe de busca track:"..." / artist:"..."
    return texto.replace('"', "")


@dataclass(frozen=True)
class InfoFaixa:
    """O que as APIs externas sabem sobre a faixa: capa e duração."""
    capa: str = FALLBACK_IMAGE_KEY
    duracao: float = 0.0  # segundos; 0 = desconhecida
    fonte: str = ""       # "Spotify", "Deezer" ou "" se não encontrou


def buscar_info_spotify(artista: str, musica: str) -> InfoFaixa | None:
    """Capa 640x640 e duração da faixa na API do Spotify."""
    params = {
        "q": f'track:"{_sem_aspas(musica)}" artist:"{_sem_aspas(artista)}"',
        "type": "track",
        "limit": 1,
    }
    # 1ª tentativa com o token atual; se der 401, renova e tenta mais uma vez
    for forcar in (False, True):
        token = SPOTIFY.token(forcar_renovacao=forcar)
        if not token:
            return None
        try:
            resp = HTTP.get(
                "https://api.spotify.com/v1/search",
                headers={"Authorization": f"Bearer {token}"},
                params=params,
                timeout=TIMEOUT_HTTP,
            )
        except requests.RequestException:
            return None

        if resp.status_code == 401:
            continue
        if not resp.ok:
            return None
        try:
            faixa = resp.json()["tracks"]["items"][0]
            imagens = (faixa.get("album") or {}).get("images") or []
            capa = imagens[0]["url"] if imagens else None  # o Spotify devolve a maior primeiro
            duracao = float(faixa.get("duration_ms") or 0) / 1000
        except (ValueError, KeyError, IndexError, TypeError, AttributeError):
            # Nenhum resultado ou JSON fora do formato esperado
            return None
        if not capa or not isinstance(capa, str):
            return None
        return InfoFaixa(capa, duracao, "Spotify")
    return None


def buscar_info_deezer(artista: str, musica: str) -> InfoFaixa | None:
    """Fallback na API pública do Deezer."""
    try:
        resp = HTTP.get(
            "https://api.deezer.com/search",
            params={"q": f'artist:"{_sem_aspas(artista)}" track:"{_sem_aspas(musica)}"', "limit": 1},
            timeout=TIMEOUT_HTTP,
        )
        faixa = resp.json()["data"][0]
        album = faixa.get("album") or {}
        capa = album.get("cover_xl") or album.get("cover_big") or album.get("cover_medium")
        duracao = float(faixa.get("duration") or 0)
    except (requests.RequestException, ValueError, KeyError, IndexError, TypeError, AttributeError):
        # Rede falhou, nenhum resultado ou JSON fora do formato esperado
        return None
    if not capa or not isinstance(capa, str):
        return None
    return InfoFaixa(capa, duracao, "Deezer")


# chave -> (info, válido_até). Faixas encontradas valem para sempre; falhas expiram,
# para que uma queda momentânea de rede não prenda o fallback naquela faixa.
_CACHE_INFO: dict[str, tuple[InfoFaixa, float]] = {}


def _guardar_info(chave: str, info: InfoFaixa, valido_ate: float) -> None:
    _CACHE_INFO.pop(chave, None)
    _CACHE_INFO[chave] = (info, valido_ate)
    while len(_CACHE_INFO) > MAX_ITENS_CACHE:
        del _CACHE_INFO[next(iter(_CACHE_INFO))]  # remove o mais antigo


def buscar_info_faixa(artista: str, musica: str) -> InfoFaixa:
    """Busca no Spotify, depois no Deezer; se nada der certo, usa o fallback do Discord."""
    chave = f"{artista}\x00{musica}".casefold()
    item = _CACHE_INFO.get(chave)
    if item and time.time() < item[1]:
        return item[0]

    info = buscar_info_spotify(artista, musica) or buscar_info_deezer(artista, musica)
    if info:
        _guardar_info(chave, info, math.inf)
        return info
    info = InfoFaixa()
    _guardar_info(chave, info, time.time() + TTL_INFO_NAO_ENCONTRADA)
    return info


def botao_ouvir(player: str, artista: str, titulo: str) -> list[dict] | None:
    """Botão que abre a busca da faixa no próprio player."""
    if not MOSTRAR_BOTAO_OUVIR or player not in LINKS_BUSCA_PLAYER:
        return None
    rotulo, modelo = LINKS_BUSCA_PLAYER[player]
    url = modelo.format(q=quote(f"{artista} {titulo}", safe=""))
    return [{"label": rotulo[:32], "url": url[:512]}]  # limites do Discord


# ==============================================================================
# UTILITÁRIOS DE TEXTO E TEMPO
# ==============================================================================
_SUFIXOS_REMOVIVEIS = tuple(
    s.lower()
    for s in (
        " - Ao Vivo",
        " (Ao Vivo)",
        " - Remastered",
        " (Remastered)",
        " [Explicit]",
        " (Explicit)",
    )
)


def limpar_titulo_se_longo(titulo: str) -> str:
    if MAX_CHARS_TITULO_LIMPO is None or len(titulo) <= MAX_CHARS_TITULO_LIMPO:
        return titulo
    titulo_lower = titulo.lower()
    for sufixo in _SUFIXOS_REMOVIVEIS:
        if titulo_lower.endswith(sufixo):
            return titulo[: -len(sufixo)].strip()
    return titulo


def texto_valido(texto: str | None, padrao: str, limpar_longo: bool = False) -> str:
    """Garante o tamanho mínimo (2) e máximo (128) exigidos pelo Discord."""
    valor = (texto or "").strip() or padrao
    if limpar_longo:
        valor = limpar_titulo_se_longo(valor)
    return valor.ljust(2)[:128]


def calcular_posicao_real(timeline) -> tuple[float, float, float, bool]:
    """Compensa o congelamento do SMTC usando last_updated_time."""
    if not timeline or not timeline.end_time:
        return 0.0, 0.0, 0.0, False

    duracao = timeline.end_time.total_seconds()
    pos_bruta = timeline.position.total_seconds() if timeline.position else 0.0
    posicao = pos_bruta
    tem_timestamp = False

    ultimo_update = getattr(timeline, "last_updated_time", None)
    if ultimo_update and ultimo_update.year > 2000:
        if ultimo_update.tzinfo is None:
            ultimo_update = ultimo_update.replace(tzinfo=timezone.utc)
        decorrido = (datetime.now(timezone.utc) - ultimo_update).total_seconds()
        if 0 <= decorrido < duracao:
            posicao += decorrido
            tem_timestamp = True

    return max(0.0, min(posicao, duracao)), duracao, pos_bruta, tem_timestamp


# ==============================================================================
# SESSÃO WINDOWS (SMTC)
# ==============================================================================
def _identificar_player(app_id: str | None) -> str | None:
    app_id = (app_id or "").lower()
    if "tidal" in app_id:
        player = "tidal"
    elif "amazon" in app_id and "music" in app_id:
        player = "amazon"
    else:
        return None
    return player if player in PLAYERS_ALVO else None


class MonitorSMTC:
    """Mantém um único MediaManager em vez de pedir um novo a cada 0,5 s."""

    def __init__(self):
        self._manager = None

    def resetar(self) -> None:
        self._manager = None

    async def sessao_tocando(self):
        """Retorna (player, sessão) do player com maior prioridade que esteja tocando."""
        if self._manager is None:
            self._manager = await MediaManager.request_async()

        tocando: dict[str, object] = {}
        for sessao in self._manager.get_sessions():
            player = _identificar_player(sessao.source_app_user_model_id)
            if not player or player in tocando:
                continue
            info = sessao.get_playback_info()
            if info and info.playback_status == PlaybackStatus.PLAYING:
                tocando[player] = sessao

        for player in PLAYERS_ALVO:
            if player in tocando:
                return player, tocando[player]
        return None, None


# ==============================================================================
# LÓGICA DA PRESENÇA
# ==============================================================================
@dataclass
class EstadoPresenca:
    """O que foi enviado por último ao Discord."""
    faixa: str | None = None
    info: InfoFaixa = InfoFaixa()
    inicio: float | None = None
    duracao: float = 0.0
    pos_bruta: float | None = None


class RelogioLocal:
    """Conta o tempo da faixa por conta própria, para quando o player não informa
    a posição ao Windows. Pausa junto com a música e continua de onde parou."""

    def __init__(self):
        self.faixa: str | None = None
        self.acumulado = 0.0
        self.desde: float | None = None  # quando voltou a tocar; None = pausado

    def tocando(self, faixa: str, agora: float) -> None:
        if faixa != self.faixa:
            self.faixa, self.acumulado, self.desde = faixa, 0.0, agora
        elif self.desde is None:
            self.desde = agora

    def pausar(self, agora: float) -> None:
        if self.desde is not None:
            self.acumulado += agora - self.desde
            self.desde = None

    def posicao(self, agora: float, duracao: float) -> float:
        pos = self.acumulado + (agora - self.desde if self.desde is not None else 0.0)
        if pos > duracao + 2:  # passou do fim: a faixa provavelmente repetiu
            self.acumulado, self.desde, pos = 0.0, agora, 0.0
        return pos


LIMPAR = object()  # sentinela: apagar o status no Discord


async def calcular_atualizacao(player, sessao, estado: EstadoPresenca, relogio: RelogioLocal):
    """Retorna o payload para rpc.update, LIMPAR, ou None se nada mudou."""
    agora = time.time()
    if sessao is None:
        relogio.pausar(agora)
        if estado.faixa is None:
            return None
        estado.__init__()  # volta ao estado inicial
        return LIMPAR

    props = await sessao.try_get_media_properties_async()
    # Durante a troca de faixa o SMTC às vezes devolve título vazio por um instante;
    # ignorar evita mandar "Faixa desconhecida" e uma busca inútil.
    if not props or not (props.title or "").strip():
        return None

    titulo = texto_valido(props.title, "Faixa desconhecida", limpar_longo=True)
    artista = texto_valido(props.artist, "Artista desconhecido")
    album = texto_valido(props.album_title, player or "Música")
    chave_faixa = f"{player}:{artista} - {titulo}"
    mudou_faixa = chave_faixa != estado.faixa
    relogio.tocando(chave_faixa, agora)  # marca o início antes da busca, que pode demorar

    if mudou_faixa:
        estado.info = await asyncio.to_thread(buscar_info_faixa, artista, titulo)

    posicao, duracao, pos_bruta, confiavel = calcular_posicao_real(
        sessao.get_timeline_properties()
    )
    fonte_tempo = "player"
    if duracao <= 0 and estado.info.duracao > 0:
        # O player não informou o tempo: usa a duração do Spotify/Deezer
        # e o relógio local para a posição.
        agora = time.time()
        duracao = estado.info.duracao
        posicao = min(relogio.posicao(agora, duracao), duracao)
        confiavel = True
        fonte_tempo = estado.info.fonte
    novo_inicio = time.time() - posicao

    mudou_duracao = abs(duracao - estado.duracao) > 1.5
    pulou_tempo = False
    if not mudou_faixa and duracao > 0:
        if estado.inicio is None:
            pulou_tempo = True
        elif confiavel:
            pulou_tempo = abs(novo_inicio - estado.inicio) > 1.8
        elif pos_bruta != estado.pos_bruta:
            pulou_tempo = abs(novo_inicio - estado.inicio) > 2.0

    if not (mudou_faixa or mudou_duracao or pulou_tempo):
        return None

    tempo = f"{int(posicao)}s / {int(duracao)}s, tempo via {fonte_tempo}"
    if mudou_faixa:
        estado.faixa = chave_faixa
        print(f"[{player}] {artista} - {titulo} ({tempo})")
    else:
        print(f"[{player}] Sincronizado: {tempo}")

    payload = {
        "activity_type": ActivityType.LISTENING,
        "status_display_type": StatusDisplayType.DETAILS,
        "details": titulo,
        "state": artista,
        "large_image": estado.info.capa,
        "large_text": album,
    }
    if botoes := botao_ouvir(player, artista, titulo):
        payload["buttons"] = botoes
    if duracao > 0:
        payload["start"] = round(novo_inicio)
        payload["end"] = round(novo_inicio + duracao)
        estado.inicio, estado.duracao = novo_inicio, duracao
    else:
        estado.inicio, estado.duracao = None, 0.0
    estado.pos_bruta = pos_bruta
    return payload


# ==============================================================================
# DISCORD RPC
# ==============================================================================
async def conectar_discord(client_id: str) -> AioPresence:
    while True:
        rpc = AioPresence(client_id)
        try:
            await rpc.connect()
            print("[OK] Conectado ao Discord!")
            return rpc
        except Exception as e:
            print(f"[Aguardando] Discord não encontrado ({e}). Tentando novamente em 5s...")
            await asyncio.sleep(5)


async def fechar_discord(rpc: AioPresence) -> None:
    try:
        resultado = rpc.close()
        if asyncio.iscoroutine(resultado):
            await resultado
    except Exception:
        pass


async def loop_principal():
    if not DISCORD_CLIENT_ID.isdigit():
        raise ValueError(
            f"DISCORD_CLIENT_ID ausente ou inválido. Copie config.example.json para "
            f"{ARQUIVO_CONFIG.name} e preencha com o Application ID numérico do Discord."
        )
    if not SPOTIFY.configurado:
        print("[Aviso] Credenciais do Spotify ausentes: capas e durações virão só do Deezer.")

    smtc = MonitorSMTC()
    rpc = await conectar_discord(DISCORD_CLIENT_ID)
    estado = EstadoPresenca()
    relogio = RelogioLocal()
    print(f"[Ativo] Monitorando players ({', '.join(PLAYERS_ALVO)})...")

    while True:
        # 1) Ler o player. Erro aqui NÃO é problema do Discord: não reconecta.
        acao = None
        try:
            player, sessao = await smtc.sessao_tocando()
            acao = await calcular_atualizacao(player, sessao, estado, relogio)
        except Exception as e:
            print(f"[SMTC] Falha ao ler o player ({e!r}); tentando de novo...")
            smtc.resetar()

        # 2) Enviar ao Discord. Só um erro aqui dispara a reconexão.
        if acao is not None:
            try:
                if acao is LIMPAR:
                    await rpc.clear()
                    print("[Parado] Status limpo.")
                else:
                    await rpc.update(**acao)
            except Exception as e:
                print(f"[Reconectando] Conexão perdida com o Discord ({e})...")
                await fechar_discord(rpc)
                rpc = await conectar_discord(DISCORD_CLIENT_ID)
                estado = EstadoPresenca()

        await asyncio.sleep(INTERVALO_POLLING)


if __name__ == "__main__":
    try:
        asyncio.run(loop_principal())
    except KeyboardInterrupt:
        print("\nEncerrado.")
    except Exception:
        print("\n=== ERRO ENCONTRADO ===")
        traceback.print_exc()
        input("\nPressione ENTER para fechar...")
