"use strict";
// Todo dado vindo da API é inserido com textContent (nunca innerHTML), então não vira HTML/script.

const INTERVALO_MS = 2000;
const PASSO_META = 250;
const CAPACIDADE_ML = 1000;       // só para o desenho do nível na aba Garrafa
const CIRC = 2 * Math.PI * 96;    // circunferência do anel (r = 96)
const SIM_MAX_ML = 2000;          // limite do nível simulado (o servidor confere de novo)

let estado = null;
let assinaturaEventos = "";       // evita redesenhar a lista sem mudança (mantém o foco nos botões)
let ultAvisoVisto = null;         // maior id de aviso já visto; null = página acabou de abrir

const $ = (id) => document.getElementById(id);
const fmt = (n) => Math.round(n).toLocaleString("pt-BR");

function el(tag, classe, texto) {
  const e = document.createElement(tag);
  if (classe) e.className = classe;
  if (texto !== undefined) e.textContent = texto;
  return e;
}
function limpa(no) { while (no.firstChild) no.removeChild(no.firstChild); }
function numComUnid(alvo, numero, unid) {   // "1.900 ml" com a unidade menor
  limpa(alvo);
  alvo.appendChild(document.createTextNode(numero + " "));
  alvo.appendChild(el("span", "unid", unid));
}

// preferência local (o navegador pode bloquear o armazenamento: aí vale o padrão)
function lePref(chave, padrao) {
  try { const v = localStorage.getItem(chave); return v === null ? padrao : v === "1"; } catch (e) { return padrao; }
}
function gravaPref(chave, valor) {
  try { localStorage.setItem(chave, valor ? "1" : "0"); } catch (e) { /* sem armazenamento */ }
}

// ------------------------------ navegação ------------------------------
function mostraTela() {
  const nome = (location.hash || "#hoje").slice(1);
  const valida = ["hoje", "historico", "garrafa"].includes(nome) ? nome : "hoje";
  for (const t of ["hoje", "historico", "garrafa"]) {
    $("tela-" + t).classList.toggle("escondido", t !== valida);
  }
  document.querySelectorAll(".abas a").forEach((a) => {
    const ativa = a.dataset.tela === valida;
    a.classList.toggle("ativa", ativa);
    if (ativa) a.setAttribute("aria-current", "page"); else a.removeAttribute("aria-current");
  });
}
window.addEventListener("hashchange", () => { if (!location.hash.startsWith("#historico")) fechaDia(); mostraTela(); });

// ------------------------------ status ------------------------------
function renderStatus(s, falhou) {
  const c = s ? s.conexao : null;
  const online = !!(c && c.online);
  let txt = "Servidor parado";
  if (!falhou && c) {
    txt = online ? (c.modo === "replay" ? "Replay" : (c.modo === "simulação" ? "Simulação" : "Online"))
                 : (c.mqtt ? "Sem leituras" : "Offline");
  }
  document.querySelectorAll("[data-status]").forEach((p) => {
    p.classList.toggle("on", !falhou && online);
    p.classList.toggle("off", falhou || !online);
  });
  document.querySelectorAll("[data-status-txt]").forEach((t) => { t.textContent = txt; });
}

// ------------------------------ Hoje ------------------------------
// Último gole ou descarte detectado (o mais recente dos dois). Incerto fica na lista, com Bebi / Descartei.
function ultimoGoleOuDescarte(h) {
  return h.eventos.find((e) => e.origem === "sensor" && (e.tipo === "gole" || e.tipo === "descarte")) || null;
}

function renderCard(h) {
  const card = $("card-ultimo"), btn = $("btn-card");
  const ult = ultimoGoleOuDescarte(h);
  if (ult && ult.tipo === "descarte") {
    card.classList.add("descarte");
    $("ug-rotulo").textContent = "Descarte · " + ult.hora;
    $("ug-ml").textContent = fmt(ult.saiu_g);
    btn.textContent = "Foi gole";
    btn.setAttribute("aria-label", "Foi gole: somar " + fmt(ult.saiu_g) + " ml ao consumo");
    btn.dataset.acao = "foi-gole";
    btn.dataset.resolver = String(ult.id);
    btn.disabled = false;
    btn.classList.remove("escondido");
    return;
  }
  card.classList.remove("descarte");
  const ug = h.ultimo_gole;
  if (!ug) {
    $("ug-rotulo").textContent = "Nenhum gole hoje";
    $("ug-ml").textContent = "—";
    btn.classList.add("escondido");
    return;
  }
  $("ug-rotulo").textContent = "Último gole · " + ug.hora + (ug.descontado > 0 ? " · parte descartada" : "");
  $("ug-ml").textContent = fmt(ug.ml);
  btn.textContent = "Foi descarte";
  btn.setAttribute("aria-label", "Foi descarte: informar quanto foi jogado fora");
  btn.dataset.acao = "foi-descarte";
  delete btn.dataset.resolver;
  btn.disabled = !h.eventos.some((e) => e.origem === "sensor" && e.consumo_ml > 0);
  btn.classList.remove("escondido");
}

function botao(texto, classe, dados, rotulo) {
  const b = el("button", "mini" + (classe ? " " + classe : ""), texto);
  b.type = "button";
  for (const k in dados) b.dataset[k] = dados[k];
  if (rotulo) b.setAttribute("aria-label", rotulo);
  return b;
}

function itemEvento(e) {
  const li = el("li");
  li.appendChild(el("span", "hora", e.hora));
  const ponto = el("span", "ponto");
  li.appendChild(ponto);
  const nome = el("span", "nome");
  li.appendChild(nome);
  const desc = " (evento das " + e.hora + ", " + fmt(e.saiu_g || 0) + " ml)";

  if (e.origem === "manual") {
    ponto.classList.add("atencao");
    nome.textContent = "Descarte registrado";
    if (e.ml_informado - e.ml_aplicado > 0.5) nome.appendChild(el("small", "", "informado " + fmt(e.ml_informado) + " ml"));
    li.appendChild(el("span", "val", "−" + fmt(e.ml_aplicado)));
    if (e.pode_desfazer) {
      li.appendChild(botao("Desfazer", "", { descarte: String(e.id) },
        "Desfazer descarte de " + fmt(e.ml_aplicado) + " ml registrado " + e.hora));
    }
  } else if (e.tipo === "gole") {
    ponto.classList.add("gole");
    nome.textContent = "Gole";
    if (e.descontado_g > 0) {
      nome.appendChild(el("small", "", fmt(e.descontado_g) + " ml viraram descarte"));
      li.appendChild(el("span", e.consumo_ml > 0 ? "val" : "val riscado", "+" + fmt(e.consumo_ml)));
    } else {
      if (e.zona && !e.resolvido) nome.appendChild(el("small", "", "bebeu tudo? confira"));
      li.appendChild(el("span", "val", "+" + fmt(e.saiu_g)));
      if (e.zona || e.resolvido) {
        li.appendChild(botao("Descarte", "", { resolver: String(e.id), como: "descarte" }, "Foi descarte" + desc));
      }
    }
  } else if (e.tipo === "incerto") {
    ponto.classList.add("atencao");
    nome.textContent = fmt(e.saiu_g) + " ml?";
    li.appendChild(botao("Bebi", e.sugestao === "gole" ? "forte" : "", { resolver: String(e.id), como: "gole" }, "Bebi" + desc));
    li.appendChild(botao("Descartei", e.sugestao === "descarte" ? "forte" : "", { resolver: String(e.id), como: "descarte" }, "Descartei" + desc));
  } else if (e.tipo === "descarte") {
    ponto.classList.add("atencao");
    nome.textContent = "Descarte";
    li.appendChild(el("span", "val riscado", fmt(e.saiu_g)));
    li.appendChild(botao("Gole", "", { resolver: String(e.id), como: "gole" }, "Foi gole" + desc));
  } else if (e.tipo === "reabastecimento") {
    nome.textContent = "Reabasteceu";
    nome.classList.add("apagado");
    li.appendChild(el("span", "val apagado", "+" + fmt(-e.saiu_g)));
  } else if (e.tipo === "levantou") {
    nome.textContent = "Levantou";
    nome.classList.add("apagado");
  } else {
    nome.textContent = "Não somado";
    nome.classList.add("apagado");
    li.appendChild(el("span", "val riscado", fmt(e.saiu_g)));
  }
  return li;
}

function renderHoje(s) {
  const agora = new Date(s.agora);
  $("data-hoje").textContent = agora.toLocaleDateString("pt-BR", { weekday: "short", day: "numeric", month: "short" });
  const h = s.hoje;
  $("total-hoje").textContent = fmt(h.total_ml);
  $("meta-hoje").textContent = "de " + fmt(s.meta_ml) + " ml";
  const frac = Math.min(1, h.total_ml / s.meta_ml);
  $("anel-arco").setAttribute("stroke-dasharray", (frac * CIRC).toFixed(1) + " " + CIRC.toFixed(1));
  $("anel-txt").textContent = fmt(h.total_ml) + " de " + fmt(s.meta_ml) + " ml (" + Math.round(frac * 100) + "% da meta)";

  const chipF = $("chip-faltam");
  chipF.textContent = h.faltam_ml > 0 ? "faltam " + fmt(h.faltam_ml) + " ml" : "meta batida";
  chipF.classList.toggle("ok", h.faltam_ml <= 0);

  // lembrete (mesma regra e limite do servidor)
  const al = s.alertas;
  let texto = "";
  if (h.faltam_ml > 0 && agora.getHours() >= al.hora_inicio && agora.getHours() < al.hora_fim) {
    const ult = h.ultimo_gole ? new Date(h.ultimo_gole.ts) : null;
    const min = ult ? Math.floor((agora - ult) / 60000) : null;
    if (min === null) texto = "nenhum gole ainda";
    else if (min >= al.sem_beber_min) {
      texto = (min >= 60 ? Math.floor(min / 60) + " h" + (min % 60 ? " " + (min % 60) : "") : min + " min") + " sem beber";
    }
  }
  $("txt-lembrete").textContent = texto;
  $("chip-lembrete").classList.toggle("escondido", !texto);

  renderCard(h);

  const assinatura = JSON.stringify(h.eventos);
  if (assinatura === assinaturaEventos) return;
  assinaturaEventos = assinatura;
  const lista = $("lista-eventos");
  limpa(lista);
  if (!h.eventos.length) lista.appendChild(el("li", "vazio", "Nenhum registro hoje"));
  for (const e of h.eventos) lista.appendChild(itemEvento(e));
}

// ------------------------------ Histórico ------------------------------
function renderHistorico(s) {
  const altura = 176;
  const max = Math.max(s.meta_ml * 1.15, ...s.semana.map((d) => d.total_ml));
  const barras = $("barras-semana"), eixo = $("eixo-dias");
  limpa(barras);
  limpa(eixo);
  for (const d of s.semana) {
    const classe = d.total_ml <= 0 ? " vazia" : (d.total_ml >= s.meta_ml ? " meta" : "");
    const b = el("button", "barra" + classe);
    b.type = "button";
    b.style.height = Math.max(4, (d.total_ml / max) * altura) + "px";
    b.title = d.rotulo + ": " + fmt(d.total_ml) + " ml";
    b.dataset.dia = d.dia;
    b.setAttribute("aria-label", d.rotulo + ", " + fmt(d.total_ml) + " ml. Ver o dia.");
    barras.appendChild(b);
    eixo.appendChild(el("span", d.rotulo === "Hoje" ? "hoje" : "", d.rotulo));
  }
  $("linha-meta").style.bottom = ((s.meta_ml / max) * altura) + "px";
  $("rotulo-meta").textContent = "meta " + fmt(s.meta_ml);

  if (s.media_ml) numComUnid($("media"), fmt(s.media_ml), "ml"); else $("media").textContent = "—";
  numComUnid($("dias-meta"), String(s.dias_meta), "de 7 dias");

  const m3 = s.media3, delta = $("media3-delta");
  if (m3 && m3.media_ml !== null) {
    numComUnid($("media3"), fmt(m3.media_ml), "ml/dia");
    const dif = m3.media_ml - s.meta_ml;
    delta.textContent = (dif >= 0 ? "+" + fmt(dif) + " acima" : "−" + fmt(-dif) + " da meta") +
                        (m3.dias < 3 ? " · " + m3.dias + " dia" + (m3.dias > 1 ? "s" : "") : "");
    delta.classList.remove("escondido");
  } else {
    $("media3").textContent = "sem registro";
    delta.classList.add("escondido");
  }
}

// ------------------------------ Garrafa ------------------------------
function renderGarrafa(s) {
  const c = s.conexao, g = s.garrafa;
  const temPeso = c.online && g.na_base && g.peso_g !== null;
  const ml = temPeso ? Math.max(0, g.peso_g) : null;
  $("g-peso").textContent = temPeso ? fmt(ml) : "—";
  $("g-estado").textContent = !c.online ? "sem dados"
    : (!g.na_base ? "fora da base" : (g.peso_g === null ? "sem leitura de peso" : "na base"));
  $("g-agua").style.height = temPeso ? Math.min(100, (ml / CAPACIDADE_ML) * 100) + "%" : "0%";
  $("g-desenho").setAttribute("aria-label", temPeso ? "Garrafa com " + fmt(ml) + " ml" : "Nível indisponível");

  const sim = !!g.simulada;
  $("sim-nivel").classList.toggle("escondido", !sim);
  if (sim) {
    $("sim-menos").disabled = g.peso_g <= 0;
    $("sim-mais").disabled = g.peso_g >= SIM_MAX_ML;
    $("sim-encher").disabled = g.peso_g >= CAPACIDADE_ML;
  }

  $("g-meta").textContent = fmt(s.meta_ml);
  $("meta-menos").disabled = s.meta_ml - PASSO_META < 500;
  $("meta-mais").disabled = s.meta_ml + PASSO_META > 5000;

  const sub = $("g-conexao");
  if (c.modo === "replay") sub.textContent = "Replay de CSV";
  else if (c.modo === "simulação") sub.textContent = "Simulação (sem garrafa)";
  else if (!c.mqtt) sub.textContent = "MQTT desconectado";
  else sub.textContent = c.ultima_msg_s === null ? "MQTT · nenhuma leitura ainda"
                                                 : "MQTT · última leitura há " + c.ultima_msg_s.toFixed(1).replace(".", ",") + " s";
  sub.classList.toggle("ruim", !c.online);

  const semMqtt = c.modo !== "ao vivo";
  $("g-modo").textContent = c.modo === "replay" ? "Replay de CSV" : (c.modo === "simulação" ? "Simulação" : "Ao vivo");
  const mqtt = $("g-mqtt");
  mqtt.textContent = semMqtt ? "não usado" : (c.mqtt ? c.broker : "desconectado");
  mqtt.className = semMqtt || c.mqtt ? "ok" : "ruim";
  $("g-recebidas").textContent = c.recebidas.toLocaleString("pt-BR");
  $("g-descartadas").textContent = c.descartadas.toLocaleString("pt-BR");
  $("g-incl").textContent = c.online ? g.incl.toFixed(0) + "°" : "—";

  const podeTarar = c.online && g.pode_tarar;
  $("btn-tara").disabled = !podeTarar;
  $("motivo-tara").textContent = !c.online ? "precisa de leituras chegando da garrafa"
    : (g.pode_tarar ? "com a garrafa vazia e parada na base" : g.motivo_tara);
}

// ------------------------------ Histórico · detalhe do dia ------------------------------
const NS = "http://www.w3.org/2000/svg";
const COR = { gole: "#1F6FA8", descarte: "#D9682B", reab: "#7B5EA7" };   // validados (contraste e daltonismo)
let diaAberto = null;
let assinaturaDia = "";

function sv(tag, attrs, pai) {
  const e = document.createElementNS(NS, tag);
  for (const k in attrs) e.setAttribute(k, attrs[k]);
  if (pai) pai.appendChild(e);
  return e;
}
function svTexto(pai, x, y, texto, ancora) {
  const t = sv("text", { x: x, y: y, "text-anchor": ancora || "middle" }, pai);
  t.textContent = texto;
  return t;
}
function topoBonito(v) {                     // 0 -> 250; senão arredonda para cima em passos de 250
  return Math.max(250, Math.ceil(v / 250) * 250);
}
function leitura(alvo, partes) {             // partes: [texto, negrito?]
  limpa(alvo);
  for (const [txt, forte] of partes) alvo.appendChild(forte ? el("b", "", txt) : document.createTextNode(txt));
}
function faixaHoras(eventos) {
  const hs = eventos.map((e) => Number(e.hora.slice(0, 2)));
  return [Math.min(6, ...hs), Math.max(23, ...hs)];
}

const NOME_EV = { gole: "Gole", descarte: "Descarte", reabastecimento: "Reabasteceu", incerto: "Incerto", levantou: "Levantou" };
const COR_EV = { gole: COR.gole, descarte: COR.descarte, reabastecimento: COR.reab, incerto: COR.descarte };

// Nível da garrafa ao longo do dia: degraus a partir do peso antes/depois de cada movimento.
// Entre dois eventos o nível fica parado; se o próximo começa de outro peso (ajuste, deriva da
// balança), o degrau aparece no instante desse evento.
function grafNivel(dados, ehHoje) {
  const box = $("graf-geral");
  limpa(box);
  const leit = $("leitura-geral");
  const minutos = (hora) => Number(hora.slice(0, 2)) * 60 + Number(hora.slice(3, 5));
  const evs = dados.eventos.filter((e) => e.antes_ml !== null && e.depois_ml !== null && e.tipo !== "levantou")
    .map((e) => ({ ...e, t: minutos(e.hora) }));
  if (!evs.length) { leitura(leit, [["Sem leituras de nível neste dia.", false]]); return; }
  const [h0, h1] = faixaHoras(dados.eventos);
  const t0 = h0 * 60, t1 = (h1 + 1) * 60;
  const agora = new Date();
  const tFim = ehHoje ? Math.min(t1, Math.max(evs[evs.length - 1].t, agora.getHours() * 60 + agora.getMinutes())) : t1;
  const W = 320, H = 170, L = 34, R = 8, T = 10, B = 20, pw = W - L - R, ph = H - T - B;
  const topo = topoBonito(Math.max(...evs.map((e) => Math.max(e.antes_ml, e.depois_ml))));
  const x = (t) => L + ((t - t0) / (t1 - t0)) * pw;
  const y = (v) => T + ph - (v / topo) * ph;
  const svg = sv("svg", { viewBox: `0 0 ${W} ${H}`, role: "img",
    "aria-label": "Nível da garrafa ao longo do dia. Os movimentos estão na lista Ações do dia." }, box);
  for (const g of [0, topo / 2, topo]) {
    sv("line", { x1: L, x2: W - R, y1: y(g), y2: y(g), stroke: "#E3ECEF", "stroke-width": 1 }, svg);
    svTexto(svg, L - 4, y(g) + 3, fmt(g), "end");
  }
  for (let h = h0; h <= h1 + 1; h += 3) svTexto(svg, x(h * 60), H - 6, h + "h");
  let d = `M${x(t0)},${y(evs[0].antes_ml)}`;
  for (const e of evs) d += ` H${x(e.t)} V${y(e.antes_ml)} V${y(e.depois_ml)}`;
  d += ` H${x(tFim)}`;
  // área clara sob a linha (ajuda a ler "quanto tinha"), depois a linha
  sv("path", { d: d + ` V${y(0)} H${x(t0)} Z`, fill: "rgba(31, 111, 168, .08)", stroke: "none" }, svg);
  sv("path", { d: d, fill: "none", stroke: "#0F2A33", "stroke-width": 2, "stroke-linejoin": "round" }, svg);
  for (const e of evs) {
    sv("circle", { cx: x(e.t), cy: y(e.depois_ml), r: 4.5, fill: COR_EV[e.tipo] || "#9AAEB4", stroke: "#FFFFFF", "stroke-width": 2 }, svg);
  }
  const cruz = sv("line", { y1: T, y2: T + ph, stroke: "#5B6E75", "stroke-width": 1, opacity: 0 }, svg);
  const capa = sv("rect", { class: "capa", x: L, y: T, width: pw, height: ph, tabindex: 0,
    "aria-label": "Movimentos: " + evs.map((e) => e.hora + " " + (NOME_EV[e.tipo] || e.tipo) + ", garrafa com " + fmt(e.depois_ml) + " ml").join("; ") }, svg);
  const mostra = (e) => {
    cruz.setAttribute("x1", x(e.t)); cruz.setAttribute("x2", x(e.t)); cruz.setAttribute("opacity", 1);
    const delta = e.depois_ml - e.antes_ml;
    leitura(leit, [[e.hora + " · " + (NOME_EV[e.tipo] || e.tipo) + " ", false],
                   [(delta >= 0 ? "+" : "−") + fmt(Math.abs(delta)), true], [" ml · garrafa com ", false],
                   [fmt(e.depois_ml), true], [" ml", false]]);
  };
  const maisPerto = (ev) => {
    const r = svg.getBoundingClientRect();
    const t = t0 + (((ev.clientX - r.left) * (W / r.width) - L) / pw) * (t1 - t0);
    return evs.reduce((a, b) => (Math.abs(b.t - t) < Math.abs(a.t - t) ? b : a));
  };
  capa.addEventListener("pointermove", (ev) => mostra(maisPerto(ev)));
  capa.addEventListener("click", (ev) => mostra(maisPerto(ev)));
  capa.addEventListener("focus", () => mostra(evs[evs.length - 1]));
}

function renderTotais(dados) {
  const t = dados.totais || { consumo_ml: dados.total_ml, descarte_ml: 0, reabastecido_ml: 0 };
  numComUnidPequena($("tot-consumo"), t.consumo_ml);
  numComUnidPequena($("tot-descarte"), t.descarte_ml);
  numComUnidPequena($("tot-reab"), t.reabastecido_ml);
}
function numComUnidPequena(alvo, v) {
  limpa(alvo);
  alvo.appendChild(document.createTextNode(fmt(v) + " "));
  alvo.appendChild(el("small", "", "ml"));
}

function grafConsumo(dados, ehHoje) {
  const box = $("graf-consumo");
  limpa(box);
  const [h0, h1] = faixaHoras(dados.eventos);
  const t0 = h0 * 60, t1 = (h1 + 1) * 60;
  const minutos = (hora) => Number(hora.slice(0, 2)) * 60 + Number(hora.slice(3, 5));
  let soma = 0;
  const pontos = dados.eventos.filter((e) => e.consumo_ml > 0)
    .map((e) => ({ t: minutos(e.hora), hora: e.hora, ml: e.consumo_ml, total: (soma += e.consumo_ml) }));
  const agora = new Date();
  const tFim = ehHoje ? Math.min(t1, Math.max(t0, agora.getHours() * 60 + agora.getMinutes())) : t1;
  const W = 320, H = 170, L = 32, R = 8, T = 14, B = 20, pw = W - L - R, ph = H - T - B;
  const topo = topoBonito(Math.max(dados.meta_ml, soma) * 1.08);
  const x = (t) => L + ((t - t0) / (t1 - t0)) * pw;
  const y = (v) => T + ph - (v / topo) * ph;
  const svg = sv("svg", { viewBox: `0 0 ${W} ${H}`, role: "img",
    "aria-label": "Consumo acumulado: " + fmt(soma) + " ml de " + fmt(dados.meta_ml) + " ml" }, box);
  sv("line", { x1: L, x2: W - R, y1: y(0), y2: y(0), stroke: "#E3ECEF", "stroke-width": 1 }, svg);
  svTexto(svg, L - 4, y(0) + 3, "0", "end");
  // linha da meta
  sv("line", { x1: L, x2: W - R, y1: y(dados.meta_ml), y2: y(dados.meta_ml), stroke: "#C9731A", "stroke-width": 1.5, "stroke-dasharray": "5 4" }, svg);
  svTexto(svg, L - 4, y(dados.meta_ml) + 3, fmt(dados.meta_ml), "end");
  for (let h = h0; h <= h1 + 1; h += 3) svTexto(svg, x(h * 60), H - 6, h + "h");
  // degraus do acumulado
  let d = `M${x(t0)},${y(0)}`;
  for (const p of pontos) d += ` H${x(p.t)} V${y(p.total)}`;
  d += ` H${x(Math.max(tFim, pontos.length ? pontos[pontos.length - 1].t : t0))}`;
  sv("path", { d: d, fill: "none", stroke: COR.gole, "stroke-width": 2, "stroke-linejoin": "round" }, svg);
  for (const p of pontos) sv("circle", { cx: x(p.t), cy: y(p.total), r: 4, fill: COR.gole, stroke: "#FFFFFF", "stroke-width": 2 }, svg);

  const leit = $("leitura-consumo");
  if (!pontos.length) { leitura(leit, [["Nenhum gole neste dia.", false]]); return; }
  const cruz = sv("line", { y1: T, y2: T + ph, stroke: "#5B6E75", "stroke-width": 1, opacity: 0 }, svg);
  const capa = sv("rect", { class: "capa", x: L, y: T, width: pw, height: ph, tabindex: 0,
    "aria-label": "Goles do dia: " + pontos.map((p) => p.hora + " mais " + fmt(p.ml) + " ml").join(", ") }, svg);
  const mostra = (p) => {
    cruz.setAttribute("x1", x(p.t)); cruz.setAttribute("x2", x(p.t)); cruz.setAttribute("opacity", 1);
    leitura(leit, [[p.hora + " · ", false], ["+" + fmt(p.ml), true], [" ml · ", false], [fmt(p.total), true], [" ml no dia", false]]);
  };
  const maisPerto = (ev) => {
    const r = svg.getBoundingClientRect();
    const t = t0 + (((ev.clientX - r.left) * (W / r.width) - L) / pw) * (t1 - t0);
    return pontos.reduce((a, b) => (Math.abs(b.t - t) < Math.abs(a.t - t) ? b : a));
  };
  capa.addEventListener("pointermove", (ev) => mostra(maisPerto(ev)));
  capa.addEventListener("click", (ev) => mostra(maisPerto(ev)));
  capa.addEventListener("focus", () => mostra(pontos[pontos.length - 1]));
}

function itemDia(e) {
  const li = el("li");
  li.appendChild(el("span", "hora", e.hora));
  const ponto = el("span", "ponto"), nome = el("span", "nome");
  li.appendChild(ponto);
  li.appendChild(nome);
  if (e.tipo === "gole") {
    ponto.classList.add("gole");
    nome.textContent = "Gole";
    if (e.descontado_ml > 0) nome.appendChild(el("small", "", fmt(e.descontado_ml) + " ml viraram descarte"));
    li.appendChild(el("span", e.consumo_ml > 0 ? "val" : "val riscado", "+" + fmt(e.consumo_ml)));
  } else if (e.tipo === "descarte" || e.tipo === "descarte_manual") {
    ponto.classList.add("atencao");
    nome.textContent = e.tipo === "descarte" ? "Descarte" : "Descarte registrado";
    li.appendChild(el("span", "val riscado", fmt(e.saiu_ml)));
  } else if (e.tipo === "incerto") {
    ponto.classList.add("atencao");
    nome.textContent = "Incerto (não somado)";
    li.appendChild(el("span", "val riscado", fmt(e.saiu_ml)));
  } else if (e.tipo === "reabastecimento") {
    nome.textContent = "Reabasteceu";
    nome.classList.add("apagado");
    li.appendChild(el("span", "val apagado", "+" + fmt(-e.saiu_ml)));
  } else {
    nome.textContent = "Levantou";
    nome.classList.add("apagado");
  }
  return li;
}

function renderDia(dados) {
  const ehHoje = dados.rotulo === "Hoje";
  $("dia-titulo").textContent = dados.rotulo;
  $("dia-total").textContent = fmt(dados.total_ml) + " de " + fmt(dados.meta_ml) + " ml";
  $("dia-total").classList.toggle("ok", dados.total_ml >= dados.meta_ml);
  grafNivel(dados, ehHoje);
  renderTotais(dados);
  grafConsumo(dados, ehHoje);
  if ($("graf-geral").firstChild) leitura($("leitura-geral"), [["Toque no gráfico para ver cada movimento.", false]]);
  const lista = $("dia-lista");
  limpa(lista);
  const evs = dados.eventos.filter((e) => e.tipo !== "levantou").reverse();
  if (!evs.length) lista.appendChild(el("li", "vazio", "Nada registrado neste dia"));
  for (const e of evs) lista.appendChild(itemDia(e));
}

function erroDia(texto) {
  $("dia-titulo").textContent = "Dia indisponível";
  $("dia-total").textContent = "—";
  leitura($("leitura-geral"), [[texto, false]]);
  limpa($("graf-geral")); limpa($("graf-consumo")); limpa($("dia-lista"));
  for (const id of ["tot-consumo", "tot-descarte", "tot-reab"]) $(id).textContent = "—";
  leitura($("leitura-consumo"), [["", false]]);
}

async function carregaDia() {
  if (!diaAberto) return;
  let r, dados = {};
  try {
    r = await fetch("/api/dia?d=" + encodeURIComponent(diaAberto), { cache: "no-store" });
    try { dados = await r.json(); } catch (e) { /* corpo vazio */ }
  } catch (e) {
    return erroDia("Sem resposta do servidor. Ele está rodando e na mesma rede?");
  }
  if (!r.ok) {
    // servidor antigo (sem a rota /api/dia) responde 404 "não encontrado"
    return erroDia(r.status === 404 && dados.erro === "não encontrado"
      ? "O servidor está desatualizado: reinicie o smartbottle.py."
      : (dados.erro || "Erro " + r.status + " ao buscar o dia."));
  }
  const assinatura = JSON.stringify(dados);
  if (assinatura === assinaturaDia) return;   // nada mudou: não redesenha (mantém a leitura)
  assinaturaDia = assinatura;
  try {
    renderDia(dados);
  } catch (e) {
    console.error(e);
    erroDia("Erro ao desenhar o dia: " + e.message);
  }
}

function abreDia(d) {
  diaAberto = d;
  assinaturaDia = "";
  $("hist-semana").classList.add("escondido");
  $("hist-dia").classList.remove("escondido");
  window.scrollTo(0, 0);
  carregaDia();
  $("btn-voltar-semana").focus();
}

function fechaDia() {
  if (!diaAberto) return;
  diaAberto = null;
  $("hist-dia").classList.add("escondido");
  $("hist-semana").classList.remove("escondido");
}

// ------------------------------ notificações ------------------------------
// As regras rodam no servidor (smartbottle.py), com ou sem esta página aberta. A página só
// mostra como notificação do sistema os avisos novos que aparecem em /api/estado.
function situacaoNotif() {
  if (!("Notification" in window)) return "sem-suporte";
  if (!window.isSecureContext) return "inseguro";      // ex.: celular abrindo http://192.168...
  return Notification.permission;                      // "default" | "granted" | "denied"
}
const notifLigada = () => situacaoNotif() === "granted" && lePref("sb_notif", true);

function notificaSistema(titulo, texto, tag) {
  try {
    const n = new Notification(titulo, { body: texto, tag: tag, lang: "pt-BR" });
    n.onclick = () => { window.focus(); location.hash = "#hoje"; n.close(); };
    return true;
  } catch (e) {
    return false;   // Chrome no Android só aceita notificação via service worker
  }
}

function processaAvisos(s) {
  const lista = s.notificacoes;
  const maior = lista.reduce((m, n) => Math.max(m, n.id), 0);
  // ao abrir a página (ou se o banco foi recriado) não dispara o que já existia
  if (ultAvisoVisto === null || maior < ultAvisoVisto) { ultAvisoVisto = maior; return; }
  const novos = lista.filter((n) => n.id > ultAvisoVisto).sort((a, b) => a.id - b.id);
  ultAvisoVisto = maior;
  if (!notifLigada()) return;
  // tag por tipo: um "sem beber" novo substitui o anterior em vez de empilhar
  for (const n of novos) notificaSistema(n.titulo, n.texto, "smartbottle-" + n.tipo);
}

function renderNotif(s) {
  const st = situacaoNotif(), sw = $("sw-notif"), sub = $("notif-sub");
  const ntfy = s.alertas.ntfy ? " · ntfy ligado" : "";
  sw.disabled = st === "sem-suporte" || st === "inseguro" || st === "denied";
  sw.setAttribute("aria-checked", String(notifLigada()));
  if (st === "sem-suporte" || st === "inseguro") sub.textContent = "indisponível neste endereço" + ntfy;
  else if (st === "denied") sub.textContent = "bloqueadas no navegador" + ntfy;
  else if (notifLigada()) sub.textContent = "a cada " + s.alertas.sem_beber_min + " min sem beber" + ntfy;
  else sub.textContent = "desligadas" + ntfy;
}

async function alternaNotif() {
  const st = situacaoNotif();
  if (st === "default") {
    try { await Notification.requestPermission(); } catch (e) { /* navegador antigo */ }
    if (situacaoNotif() === "granted") {
      gravaPref("sb_notif", true);
      notificaSistema("Smart Bottle", "Notificações ativadas.", "smartbottle-teste");
    }
  } else if (st === "granted") {
    gravaPref("sb_notif", !lePref("sb_notif", true));
  }
  if (estado) renderNotif(estado);
}

// ------------------------------ dados ------------------------------
async function atualiza() {
  try {
    const r = await fetch("/api/estado", { cache: "no-store" });
    if (!r.ok) throw new Error("HTTP " + r.status);
    estado = await r.json();
  } catch (e) {
    renderStatus(estado, true);
    return;
  }
  renderStatus(estado, false);
  renderHoje(estado);
  renderHistorico(estado);
  renderGarrafa(estado);
  if (diaAberto && diaAberto === estado.semana[estado.semana.length - 1].dia) carregaDia();   // hoje: ao vivo
  renderNotif(estado);
  processaAvisos(estado);
}

async function posta(caminho, corpo) {
  const r = await fetch(caminho, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(corpo),
  });
  let dados = {};
  try { dados = await r.json(); } catch (e) { /* corpo vazio */ }
  return { ok: r.ok, dados };
}

async function mudaMeta(delta) {
  if (!estado) return;
  const nova = estado.meta_ml + delta;
  if (nova < 500 || nova > 5000) return;
  const r = await posta("/api/meta", { meta_ml: nova });
  $("msg-garrafa").textContent = r.ok ? "" : (r.dados.erro || "Não foi possível mudar a meta.");
  atualiza();
}

async function nivelSimulado(ml) {
  const alvo = Math.max(0, Math.min(SIM_MAX_ML, Math.round(ml)));
  const r = await posta("/api/simulacao/nivel", { ml: alvo });
  $("msg-garrafa").textContent = r.ok ? "" : (r.dados.erro || "Não foi possível ajustar o nível.");
  atualiza();
}
const nivelAtual = () => (estado && estado.garrafa.peso_g) || 0;

async function tara() {
  const r = await posta("/api/tara", {});
  $("msg-garrafa").textContent = r.ok ? "Balança zerada." : (r.dados.erro || "Não foi possível zerar.");
  atualiza();
}

async function resolveEvento(id, como, botaoUsado) {
  if (botaoUsado) botaoUsado.disabled = true;
  const r = await posta("/api/evento/resolver", { id: Number(id), como: como });
  $("msg-hoje").textContent = r.ok
    ? (como === "gole" ? "Marcado como gole: entrou na soma." : "Marcado como descarte: saiu da soma.")
    : (r.dados.erro || "Não foi possível mudar o evento.");
  atualiza();
}

// ---- folha de descarte ----
function abreFolha() {
  const folha = $("folha-descarte");
  const ug = estado && estado.hoje.ultimo_gole;
  const inp = $("inp-descarte");
  inp.value = ug ? String(ug.ml) : "";
  $("msg-folha").textContent = "";
  $("btn-folha-ok").disabled = false;
  if (typeof folha.showModal === "function") {
    folha.showModal();
    inp.focus();
    inp.select();
  } else {   // navegador sem <dialog>: pergunta simples
    const v = window.prompt("Quantos ml foram descartados?", inp.value);
    if (v !== null) { inp.value = v; enviaDescarte(); }
  }
}

function fechaFolha() {
  const folha = $("folha-descarte");
  if (folha.open) folha.close();
}

async function enviaDescarte(ev) {
  if (ev) ev.preventDefault();
  const inp = $("inp-descarte");
  const ml = Number(inp.value);
  if (!Number.isFinite(ml) || ml < 1 || ml > 2000) {
    $("msg-folha").textContent = "Informe um valor entre 1 e 2000 ml.";
    inp.focus();
    return;
  }
  $("btn-folha-ok").disabled = true;
  const r = await posta("/api/descarte", { ml: Math.round(ml) });
  if (r.ok) {
    fechaFolha();
    let t = fmt(r.dados.aplicado_ml) + " ml marcados como descarte.";
    if (r.dados.nao_aplicado_ml > 0) t += " " + fmt(r.dados.nao_aplicado_ml) + " ml a mais que os goles de hoje não foram aplicados.";
    $("msg-hoje").textContent = t;
  } else {
    $("msg-folha").textContent = r.dados.erro || "Não foi possível registrar o descarte.";
    $("btn-folha-ok").disabled = false;
  }
  atualiza();
}

function cliqueCard() {
  const b = $("btn-card");
  if (b.dataset.acao === "foi-gole") resolveEvento(b.dataset.resolver, "gole", b);
  else abreFolha();
}

async function cliqueLista(ev) {
  const br = ev.target.closest("button[data-resolver]");
  if (br) return resolveEvento(br.dataset.resolver, br.dataset.como, br);
  const b = ev.target.closest("button[data-descarte]");
  if (!b) return;
  b.disabled = true;
  const r = await posta("/api/descarte/desfazer", { id: Number(b.dataset.descarte) });
  $("msg-hoje").textContent = r.ok ? "Descarte desfeito." : (r.dados.erro || "Não foi possível desfazer.");
  atualiza();
}

function alternaDetalhes() {
  const b = $("btn-detalhes");
  const abrir = b.getAttribute("aria-expanded") !== "true";
  b.setAttribute("aria-expanded", String(abrir));
  $("conexao-detalhes").classList.toggle("escondido", !abrir);
}

document.addEventListener("DOMContentLoaded", () => {
  mostraTela();
  $("meta-menos").addEventListener("click", () => mudaMeta(-PASSO_META));
  $("meta-mais").addEventListener("click", () => mudaMeta(PASSO_META));
  $("btn-tara").addEventListener("click", tara);
  $("sim-menos").addEventListener("click", () => nivelSimulado(nivelAtual() - 100));
  $("sim-mais").addEventListener("click", () => nivelSimulado(nivelAtual() + 100));
  $("sim-encher").addEventListener("click", () => nivelSimulado(CAPACIDADE_ML));
  $("btn-card").addEventListener("click", cliqueCard);
  $("form-descarte").addEventListener("submit", enviaDescarte);
  $("btn-folha-cancelar").addEventListener("click", fechaFolha);
  $("lista-eventos").addEventListener("click", cliqueLista);
  $("sw-notif").addEventListener("click", alternaNotif);
  $("btn-detalhes").addEventListener("click", alternaDetalhes);
  $("barras-semana").addEventListener("click", (ev) => {
    const b = ev.target.closest("button[data-dia]");
    if (b) abreDia(b.dataset.dia);
  });
  $("btn-voltar-semana").addEventListener("click", fechaDia);
  atualiza();
  setInterval(atualiza, INTERVALO_MS);
});
