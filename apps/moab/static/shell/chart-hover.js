(() => {
  if (!window.MoabBind) return;
  const signal = window.MoabBind("chart-hover");
  let tooltip = document.querySelector(".chart-hover");
  if (!tooltip) {
    tooltip = document.createElement("div");
    tooltip.className = "chart-hover";
    tooltip.setAttribute("aria-hidden", "true");
    tooltip.hidden = true;
    const swatch = document.createElement("span");
    const label = document.createElement("span");
    const value = document.createElement("strong");
    tooltip.append(swatch, label, value);
    document.body.append(tooltip);
  }
  const swatch = tooltip.querySelector("span");
  const label = tooltip.querySelectorAll("span")[1];
  const value = tooltip.querySelector("strong");

  function show(event) {
    const mark = event.target.closest?.("[data-chart-label]");
    if (!mark) {
      tooltip.hidden = true;
      return;
    }
    const format = window.ABOSLocalTime?.format;
    label.textContent = format?.(mark.dataset.chartLabel) ?? mark.dataset.chartLabel;
    value.textContent = (mark.dataset.chartValue || "").split(" · ").map(part => format?.(part) ?? part).join(" · ");
    const style = getComputedStyle(event.target);
    const colors = mark instanceof SVGElement ? [style.fill, style.stroke] : [style.backgroundColor];
    const paint = colors.find(color => color && !["none", "rgba(0, 0, 0, 0)"].includes(color));
    swatch.style.backgroundColor = paint || "";
    tooltip.hidden = false;
    tooltip.style.left = `${Math.max(8, Math.min(event.clientX + 12, innerWidth - tooltip.offsetWidth - 8))}px`;
    tooltip.style.top = `${Math.max(8, Math.min(event.clientY + 12, innerHeight - tooltip.offsetHeight - 8))}px`;
  }
  document.addEventListener("pointermove", show, {signal});
  window.addEventListener("scroll", () => { tooltip.hidden = true; }, {capture: true, signal});
})();
