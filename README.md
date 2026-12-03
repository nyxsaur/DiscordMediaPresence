# Discord Music Presence

Mostra no status do Discord ("Ouvindo...") a música que está tocando no **Tidal** ou no **Amazon Music** no Windows, com capa do álbum e barra de tempo.

As capas vêm da API do Spotify e, se não encontrar, do Deezer.

Se o player não informar ao Windows o tempo da música, a duração também vem do Spotify/Deezer e o script conta a posição sozinho, pausando junto com a música. Nesse modo, avançar ou voltar a música no player não é detectado.

## Requisitos

- Windows 10 ou 11
- Python 3.10 ou mais novo
- Discord aberto no computador

## Instalação

```bash
pip install -r requirements.txt
```

Copie `config.example.json` para `config.json` e preencha conforme os passos abaixo.

### 1. Criar o aplicativo no Discord

O Discord mostra o status em nome de um "aplicativo", que você cria uma vez:

1. Acesse o [Discord Developer Portal](https://discord.com/developers/applications) e faça login.
2. Clique em **New Application**, dê um nome e aceite os termos. Esse nome aparece no status como "Ouvindo **<nome>**", então escolha algo como `Música` ou `Tidal`.
3. Na página **General Information**, copie o **Application ID** e cole em `DISCORD_CLIENT_ID` no `config.json`.
4. No menu lateral, abra **Rich Presence → Art Assets** e clique em **Add Image(s)**. Envie uma imagem quadrada (recomendado 1024x1024) para ser usada quando nenhuma capa for encontrada. Dê a ela o nome `notfound_music_logo`, ou outro nome que você também coloque em `FALLBACK_IMAGE_KEY` no script.
5. Clique em **Save Changes**. A imagem pode levar alguns minutos para ficar disponível.

No Discord, confira se **Configurações → Privacidade de atividade → Compartilhar sua atividade** está ativado. Sem isso, o status não aparece.

### 2. Criar o aplicativo no Spotify (opcional, para as capas)

Sem esse passo, o script funciona e busca as capas só no Deezer.

1. Acesse o [Spotify Developer Dashboard](https://developer.spotify.com/dashboard) e faça login.
2. Clique em **Create app**. Preencha nome e descrição como quiser. Em *Redirect URI*, use `http://127.0.0.1:8888/callback`: o script não usa esse endereço, mas o campo é obrigatório. Marque **Web API** e salve.
3. Em **Settings**, copie o **Client ID** e o **Client secret** (em *View client secret*) para `SPOTIFY_CLIENT_ID` e `SPOTIFY_CLIENT_SECRET` no `config.json`.

O `config.json` já está no `.gitignore`: nunca coloque essas credenciais no código nem envie esse arquivo para o GitHub.

## Uso

```bash
python discord_presence.py
```

## Configuração

No começo de `discord_presence.py`:

- `PLAYERS_ALVO`: quais players monitorar e em que ordem de prioridade.
- `FALLBACK_IMAGE_KEY`: imagem usada quando nenhuma capa é encontrada (enviada em *Rich Presence > Art Assets* no Discord Developer Portal).
- `MAX_CHARS_TITULO_LIMPO`: remove sufixos como "(Remastered)" de títulos longos. `None` desativa.
- `MOSTRAR_BOTAO_OUVIR`: mostra o botão "Ouvir no TIDAL" / "Ouvir no Amazon Music" no status (o Discord só mostra o botão para quem vê o seu perfil, não para você). `False` desativa.

As credenciais também podem vir das variáveis de ambiente `DISCORD_CLIENT_ID`, `SPOTIFY_CLIENT_ID` e `SPOTIFY_CLIENT_SECRET`. O `DISCORD_CLIENT_ID` é obrigatório: sem ele o script não inicia.
