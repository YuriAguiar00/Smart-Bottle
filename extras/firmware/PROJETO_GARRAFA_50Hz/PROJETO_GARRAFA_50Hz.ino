// PROJETO_GARRAFA_50Hz - Smart Bottle, versão para os testes de trajetória
// BMI160 lido 50 vezes por segundo; HX711 lido sempre que tiver valor novo (~10 por segundo).
// A cada 100 ms publica UMA mensagem com 5 leituras do BMI160 + o último peso.
// Use com o logger_v2.py (o logger.py antigo e o app ainda NÃO entendem este formato).

#include <WiFi.h>
#include <PubSubClient.h>
#include <Wire.h>
#include "DFRobot_BMI160.h"
#include "secrets.h"   // copie secrets.example.h para secrets.h e preencha (não vai para o Git)

// ---------- CONFIGURAÇÃO ----------
const char* MQTT_HOST  = "broker.hivemq.com";
const int   MQTT_PORT  = 1883;

const int      HX_DT  = 4;
const int      HX_SCK = 5;
const int8_t   I2C_ADDR = 0x69;          // endereço do BMI160 no protótipo novo
const uint32_t PERIODO_IMU_US   = 20000; // 20 ms = 50 leituras por segundo
const int      AMOSTRAS_POR_MSG = 5;     // 5 leituras por mensagem = 10 mensagens por segundo
// ----------------------------------

WiFiClient espClient;
PubSubClient mqtt(espClient);
DFRobot_BMI160 bmi160;

long     pesoAtual = 0;
int16_t  buf[AMOSTRAS_POR_MSG][6];
int      nBuf = 0;
uint32_t tPrimeira = 0;
uint32_t seq = 0;
int      zerados = 0;
uint32_t proximaLeitura = 0;

// lê os 24 bits do HX711 (sem interrupção, senão dá pico)
long readHX711() {
  while (digitalRead(HX_DT) == HIGH);
  noInterrupts();
  long value = 0;
  for (int i = 0; i < 24; i++) {
    digitalWrite(HX_SCK, HIGH);
    value = (value << 1) | digitalRead(HX_DT);
    digitalWrite(HX_SCK, LOW);
  }
  digitalWrite(HX_SCK, HIGH);
  digitalWrite(HX_SCK, LOW);
  interrupts();
  if (value & 0x800000) value |= 0xFF000000;
  return value;
}

// só lê o HX711 se ele já tiver uma medida pronta (não trava o loop)
void lerPesoSeDisponivel() {
  if (digitalRead(HX_DT) == LOW) pesoAtual = readHX711();
}

void iniciarBMI160() {
  bmi160.softReset();
  bmi160.I2cInit(I2C_ADDR);
}

void connectWiFi() {
  Serial.print("Conectando ao WiFi");
  WiFi.begin(WIFI_SSID, WIFI_PASS);
  while (WiFi.status() != WL_CONNECTED) { delay(400); Serial.print("."); }
  Serial.println(" conectado!");
}

void connectMQTT() {
  mqtt.setServer(MQTT_HOST, MQTT_PORT);
  mqtt.setBufferSize(1024);
  while (!mqtt.connected()) {
    Serial.print("Conectando ao MQTT...");
    String id = "esp32-smartbottle-" + String(random(0xffff), HEX);
    if (mqtt.connect(id.c_str())) {
      Serial.println(" conectado!");
    } else {
      Serial.print(" falhou, rc="); Serial.println(mqtt.state());
      delay(2000);
    }
  }
}

// mensagem: {"v":2,"seq":N,"t":ms_da_1a_leitura,"dt":20,"p":peso_raw,"s":[[gx,gy,gz,ax,ay,az],...]}
// valores do BMI160 vão "crus" (inteiros); o logger_v2.py converte para °/s e g
void publicar() {
  String m = "{\"v\":2,\"seq\":" + String(seq++) + ",\"t\":" + String(tPrimeira) +
             ",\"dt\":" + String(PERIODO_IMU_US / 1000) + ",\"p\":" + String(pesoAtual) + ",\"s\":[";
  for (int i = 0; i < nBuf; i++) {
    m += "[";
    for (int k = 0; k < 6; k++) { m += String(buf[i][k]); if (k < 5) m += ","; }
    m += "]";
    if (i < nBuf - 1) m += ",";
  }
  m += "]}";
  mqtt.publish(MQTT_TOPIC, m.c_str());
  if (seq % 10 == 0) Serial.println(m);  // mostra 1 mensagem por segundo no Serial Monitor
}

void setup() {
  Serial.begin(115200);
  delay(500);
  if (strstr(WIFI_SSID, "CHANGE_ME") || strstr(WIFI_PASS, "CHANGE_ME") || strstr(MQTT_TOPIC, "CHANGE_ME")) {
    Serial.println("Preencha o secrets.h (copie de secrets.example.h) e grave de novo.");
    while (true) delay(1000);
  }

  pinMode(HX_DT, INPUT);
  pinMode(HX_SCK, OUTPUT);
  digitalWrite(HX_SCK, LOW);

  Wire.begin(21, 22);
  Wire.setClock(400000);  // I2C rápido, para dar tempo de ler a 50 Hz
  iniciarBMI160();

  connectWiFi();
  connectMQTT();
  Serial.println("Pronto. Publicando (50 Hz, 5 leituras por mensagem)...");
  proximaLeitura = micros();
}

void loop() {
  if (WiFi.status() != WL_CONNECTED) connectWiFi();
  if (!mqtt.connected()) connectMQTT();
  mqtt.loop();

  lerPesoSeDisponivel();

  uint32_t agora = micros();
  if ((int32_t)(agora - proximaLeitura) < 0) return;  // ainda não deu 20 ms
  if (agora - proximaLeitura > 100000) proximaLeitura = agora;  // ficou muito atrasado (ex.: reconexão)
  proximaLeitura += PERIODO_IMU_US;

  int16_t d[6] = {0};
  bmi160.getAccelGyroData(d);

  // se o BMI160 "dormiu" (tudo zero por 10 leituras = 0,2 s), acorda de novo
  if (d[3] == 0 && d[4] == 0 && d[5] == 0) {
    if (++zerados >= 10) {
      Serial.println("BMI160 sem resposta, reiniciando...");
      iniciarBMI160();
      zerados = 0;
    }
  } else {
    zerados = 0;
  }

  if (nBuf == 0) tPrimeira = millis();
  for (int k = 0; k < 6; k++) buf[nBuf][k] = d[k];
  nBuf++;

  if (nBuf == AMOSTRAS_POR_MSG) {
    publicar();
    nBuf = 0;
  }
}
