# Smart Bottle – app web (versão 3)

## O que mudou em 29/11/2026

- **Tempo de 30° a 80° interpolado** (`detector.py`, `INTERPOLAR = True`): o instante em que a
  inclinação cruza 30° e 80° é interpolado entre a leitura de antes e a de depois. O filtro de
  mediana agora é por tempo (`MEDIANA_S = 0,10 s`): a 50 Hz continua com ~5 leituras; a 4 Hz usa
  só a leitura atual. No `val1.csv` reamostrado a 4 Hz (13 defasagens), a zona difícil passou de
  9,3 certos / 5,2 incertos / 2,4 erros para 11,6 / 1,8 / 3,5 (a 50 Hz: 12 / 2 / 3). A 50 Hz o
  resultado não mudou.
- **Botão "Foi gole"** no card principal: quando o último evento detectado é um descarte, o card
  mostra o descarte e troca o "Registrar descarte" por "Foi gole: somar ao consumo".
- **Notificações** e modo **`--simular`** (veja abaixo).

## O que mudou na versão 3 (protótipo novo, 21/11/2026)

- **Detector novo** (`detector.py`): os sensores agora ficam na base e a base sai junto com a
  garrafa, então o evento é detectado pela inclinação e pela estabilidade do peso, não pela queda
  para ~ -347 g. Eixo vertical é o `az`, BMI160 no endereço 0x69.
- **Calibração 6**: fator -324,9 e tara -278103 (a tara pode ser refeita pelo botão).
- **Regra validada** sem direção: peso subiu → reabasteceu; saiu < 5 g ou inclinação < 45° →
  levantou; saiu < 70% → gole; saiu ≥ 70% e > 250 g → descarte; zona difícil (≥ 70% e ≤ 250 g)
  decidida pelo tempo de 30° a 80° (< 0,70 s descarte, > 0,80 s gole, entre os dois pergunta).
- **Falhas de sensor** (mau contato): leituras do BMI160 com tudo 0 ou tudo -1 e leituras
  inválidas do HX711 (peso saltando para ~ -850 g) são ignoradas. Se o BMI160 falhar por mais
  de 1,5 s num evento, ele vira Incerto. Se a ESP32 reiniciar, o app se recupera sozinho.
- **Tara**: só exige o peso estável; a página mostra o motivo quando o botão está bloqueado.
- **Card "Descartado"**: soma os descartes detectados pela garrafa e os registrados à mão.
- **Modo `--teste`**: roda ao vivo começando do zero, sem mexer no histórico real.
- **`zerar_hoje.py`**: apaga os eventos de hoje do histórico real (mantém tara e meta).
- **Firmware 50 Hz**: aceita as mensagens em lote (`"v":2`). O firmware antigo de 4 Hz
  continua funcionando.
- **Corrigir eventos**: Incerto tem os botões *Bebi* / *Descartei*; Descarte tem *Foi gole*;
  gole da zona difícil tem *Foi descarte*. O "Registrar descarte" antigo continua igual.
- O detector da V2 ficou guardado em `detector_v2_antigo.py` (não é usado).

Requisitos: Python 3.8+ e `pip install paho-mqtt` (a mesma biblioteca do logger.py).

## Configuração inicial (segredos)

O broker (HiveMQ público) não tem senha nem TLS, então o **tópico MQTT é a única proteção**: quem souber o nome
lê os dados da garrafa e pode publicar leituras falsas. Por isso ele e as credenciais de Wi-Fi **não ficam no repositório**.

1. Gere um tópico aleatório (o mesmo vale para o computador e para a garrafa):
   `python -c "import secrets; print('smartbottle-' + secrets.token_urlsafe(18))"`
2. Computador: defina a variável de ambiente antes de rodar o app (e o `logger_v2.py`):
   - PowerShell: `$env:SMARTBOTTLE_TOPICO="smartbottle-..."; python smartbottle.py`
   - Linux/macOS: `SMARTBOTTLE_TOPICO=smartbottle-... python smartbottle.py`
3. Firmware: em `extras/firmware/PROJETO_GARRAFA_50Hz/`, copie `secrets.example.h` para `secrets.h` e preencha
   `WIFI_SSID`, `WIFI_PASS` e `MQTT_TOPIC` (igual ao do passo 1). O `secrets.h` está no `.gitignore`.

Sem `SMARTBOTTLE_TOPICO` o app (modo ao vivo) e o logger não iniciam; o firmware também não, enquanto houver `CHANGE_ME`.

## Rodar

```bash
# Ao vivo: a garrafa publicando no broker
python smartbottle.py

# Sem garrafa: reproduz um CSV gravado pelo logger_v2 (10x mais rápido)
python smartbottle.py --replay coleta_nova.csv --velocidade 10

# Ao vivo, mas começando do zero (banco de teste, não mexe no histórico real)
python smartbottle.py --teste

# Abrir também pelo celular (mesma rede Wi-Fi)
python smartbottle.py --lan
```

Abra no navegador o endereço que aparece no terminal (padrão http://127.0.0.1:8000).
Com `--lan`, o terminal mostra também o endereço para o celular.

## Onde ajustar

- **IP, porta e broker:** bloco `CONFIGURAÇÃO` no topo de `smartbottle.py`.
- **Tópico MQTT:** variável de ambiente `SMARTBOTTLE_TOPICO` (não fica no código; veja "Configuração inicial").
- **Calibração e limiares** (fator -324,9, tara, 70%, 250 g, 0,70/0,80 s...): topo de `detector.py`.
  Com `PERGUNTAR_NA_ZONA = True`, toda a zona difícil vira pergunta.
  A tara também pode ser feita pelo botão na aba Garrafa (garrafa vazia e parada na base).

## Registrar um descarte

Use quando um gole contado foi, na verdade, água jogada fora. Na aba Hoje, o card "Último gole registrado"
mostra o valor do último gole e já preenche o campo com ele. Se aquela água foi jogada fora,
clique em "Registrar descarte". O valor é descontado dos goles de hoje, do mais recente
para o mais antigo, e o total, os gráficos e o histórico se corrigem. "Desfazer" na lista
de eventos volta tudo ao original, por até 24 h depois do registro.

## Notificações

O servidor verifica três regras a cada 30 s, mesmo sem nenhuma página aberta, e grava cada aviso
na tabela `notificacoes` (o mesmo aviso nunca é dado duas vezes):

- **Sem beber**: depois de `ALERTA_SEM_BEBER_MIN` (60 min) sem gole, das 8h às 23h, se a meta
  ainda não foi batida e a garrafa estiver online. Repete a cada 60 min até o próximo gole. Sem gole
  hoje, conta a partir das 8h (ou de quando o app foi aberto, se for mais tarde).
- **Perto da meta**: uma vez por dia, quando o consumo passar de 80% da meta.
- **Média de 3 dias**: uma vez por dia, a partir das 9h, com a média de ontem, anteontem e do dia
  anterior. Dia sem nenhum registro fica de fora da média (igual ao card "Média" do Histórico).

Limites e horários: bloco `NOTIFICAÇÕES` no topo de `smartbottle.py`.

**No navegador:** aba Garrafa → *Ativar notificações*. Funciona em http://127.0.0.1:8000 ou
localhost (Chrome, Edge, Firefox), com o app aberto em qualquer aba ou minimizado. Os avisos
também aparecem na lista "Avisos de hoje", na aba Hoje. Pelo celular com `--lan` o endereço é
http://192.168..., e o navegador não libera notificações fora de localhost/HTTPS: lá os avisos
aparecem só dentro do app (ou use o ntfy abaixo).

**Para testar rápido:** `python smartbottle.py --teste --alerta-min 1` (aviso de "sem beber"
depois de 1 min; precisa estar entre 8h e 23h e com a garrafa mandando leituras).

**Sem garrafa (simulação):** `python smartbottle.py --simular --lan` grava 3 dias de histórico
e 1.450 ml hoje (banco `dados/simulacao.db`, recriado a cada execução, sem tocar no histórico real).
Em até 30 s chegam "média de 3 dias" e "sem beber"; depois de 2 min entra um gole de 200 ml e
chega "perto da meta". Precisa estar entre 8h e 23h. Com `--alerta-min 2`, o "sem beber" se
repete a cada 2 min depois do gole simulado.

Na simulação a garrafa começa com 750 ml. A aba Garrafa ganha o card "Nível simulado"
(−/+ 100 ml e Encher). Eventos extras com `simular_evento.py` (outro terminal, app aberto):
`gole 200`, `descarte 320`, `incerto 120` (tiram água da garrafa), `reabastece 500` (põe)
e `nivel 800` (só ajusta a água). Com `--teste` o nível vem do sensor real e não é mexido.

**No iPhone:** o Safari só mostra notificações de sites instalados na tela inicial, em HTTPS e
via Web Push, que este app não usa. Para testar no iPhone, use o ntfy abaixo e abra o app pelo
Safari em `http://<IP-do-PC>:8000` (com `--lan`, mesma rede) para ver a lista "Avisos de hoje".

### Opcional: celular e aba fechada (ntfy)

1. Gere um nome de tópico aleatório (ele funciona como senha):
   `python -c "import secrets; print('smartbottle-' + secrets.token_urlsafe(18))"`
2. Instale o app **ntfy** no celular e assine esse tópico (servidor ntfy.sh).
3. Rode o app com a variável de ambiente:
   - PowerShell: `$env:SMARTBOTTLE_NTFY="smartbottle-..."; python smartbottle.py`
   - Linux/macOS: `SMARTBOTTLE_NTFY=smartbottle-... python smartbottle.py`

O tópico fica fora do código de propósito: no ntfy.sh público, quem souber o nome lê os avisos e
pode mandar avisos falsos. Não coloque o nome em código, commit ou slide, e não o mostre na página.
Sem a variável, nenhum aviso sai deste computador.

## Arquivos gerados (pasta `dados/`)

- `smartbottle.db`: eventos, meta e avisos dados (SQLite).
- `leituras_AAAAMMDD_HHMMSS.csv`: leituras brutas, no formato do logger.
- `replay.db`: eventos do modo replay (apagado a cada execução).
- `simulacao.db`: eventos sintéticos do modo `--simular` (apagado a cada execução).
- `teste.db`: eventos do modo `--teste` (apagado a cada execução; usa a tara e a meta do banco real).

## Testando no dia da apresentação

1. Hotspot do celular: redes da universidade costumam bloquear a porta 1883.
2. Rode ao vivo e levante a garrafa uma vez: aparece "Levantou" em Eventos de hoje.
3. Plano B se a rede falhar: `--replay` com o CSV gravado.
