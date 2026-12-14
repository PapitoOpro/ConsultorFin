/* Aba Cripto (Hyperliquid): evolução do valor da conta, em dólar.
   Só desenha dados já validados no servidor (data-historico = [[ms, valor], ...]); tooltip escapado. */
(function () {
  "use strict";
  var T = window.ConsultorFinTema;
  if (!T || typeof echarts === "undefined") { return; }
  var el = document.getElementById("cripto-grafico");
  if (!el) { return; }
  var pontos;
  try { pontos = JSON.parse(el.getAttribute("data-historico") || "[]"); } catch (e) { pontos = []; }
  if (pontos.length < 2) { return; }
  var C = T.cores();

  function usd(v) {
    var n = Number(v);
    return isFinite(n) ? n.toLocaleString("pt-BR", { style: "currency", currency: "USD" }) : "";
  }
  function pad(n) { return (n < 10 ? "0" : "") + n; }
  function dataHora(ms) {
    var d = new Date(ms);
    return pad(d.getDate()) + "/" + pad(d.getMonth() + 1) + "/" + d.getFullYear() + " " + pad(d.getHours()) + ":" + pad(d.getMinutes());
  }

  var g = echarts.init(el, null, { renderer: "svg" });
  g.setOption(Object.assign(T.base(C), {
    tooltip: T.tooltip(C, {
      trigger: "axis",
      formatter: function (ps) {
        var p = ps[0];
        return T.esc(dataHora(p.value[0])) + "<br>" + T.esc(usd(p.value[1]));
      }
    }),
    xAxis: { type: "time", axisLabel: { color: C.sec, hideOverlap: true }, axisTick: { show: false },
             splitLine: { show: false } },
    yAxis: { type: "value", scale: true, axisLabel: { color: C.sec, formatter: function (v) { return usd(v); } },
             splitLine: { lineStyle: { color: C.borda } } },
    series: [{
      name: "Valor da conta", type: "line", showSymbol: false, smooth: false,
      lineStyle: { color: C.primaria, width: 2 }, itemStyle: { color: C.primaria },
      data: pontos
    }]
  }));

  var agendado = false;
  window.addEventListener("resize", function () {
    if (agendado) { return; }
    agendado = true;
    window.requestAnimationFrame(function () { agendado = false; g.resize(); });
  });
})();
