# Discord Music Presence

Mostra no status do Discord ("Ouvindo...") a música que está tocando no **Tidal** ou no **Amazon Music** no Windows, com capa do álbum e barra de tempo.

As capas vêm da API do Spotify e, se não encontrar, do Deezer.

## Requisitos

- Windows 10 ou 11
- Python 3.10 ou mais novo
- Discord aberto no computador

## Instalação

```bash
pip install -r requirements.txt
```

Copie `config.example.json` para `config.json` e preencha com as credenciais do seu app no [Spotify Developer Dashboard](https://developer.spotify.com/dashboard). Sem elas, o script funciona e busca as capas só no Deezer.

## Uso

```bash
python discord_presence.py
```

## Configuração

No começo de `discord_presence.py`:

- `PLAYERS_ALVO`: quais players monitorar e em que ordem de prioridade.
- `FALLBACK_IMAGE_KEY`: imagem usada quando nenhuma capa é encontrada (enviada em *Rich Presence > Art Assets* no Discord Developer Portal).
- `MAX_CHARS_TITULO_LIMPO`: remove sufixos como "(Remastered)" de títulos longos. `None` desativa.

As credenciais também podem vir das variáveis de ambiente `SPOTIFY_CLIENT_ID`, `SPOTIFY_CLIENT_SECRET` e `DISCORD_CLIENT_ID`.
