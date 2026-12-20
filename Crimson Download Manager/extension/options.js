const $ = (id) => document.getElementById(id);
(async () => {
  const c = await getCfg();
  $("enabled").checked = !!c.enabled; $("minSize").value = c.minSizeMB; $("typeMode").value = c.typeMode;
  $("types").value = c.types.join(", "); $("hosts").value = (c.excludedHosts || []).join("\n");
})();
$("save").onclick = async () => {
  await store.set({
    enabled: $("enabled").checked, minSizeMB: Math.max(0, parseFloat($("minSize").value) || 0), typeMode: $("typeMode").value,
    types: $("types").value.split(/[\s,]+/).map((s) => s.replace(/^\./, "").toLowerCase()).filter(Boolean),
    excludedHosts: $("hosts").value.split(/\s+/).map((s) => s.toLowerCase().replace(/^https?:\/\//, "").replace(/\/.*$/, "")).filter(Boolean),
  });
  $("saved").textContent = "Saved"; setTimeout(() => ($("saved").textContent = ""), 1500);
};
