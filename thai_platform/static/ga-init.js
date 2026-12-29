window.dataLayer = window.dataLayer || [];
function gtag() {
  window.dataLayer.push(arguments);
}
gtag("js", new Date());
gtag("config", "G-Z79712QLY0");

document.addEventListener("click", (e) => {
  const partnerBtn = e.target?.closest?.("[data-open-partner]");
  if (partnerBtn) {
    gtag("event", "partner_modal_open", { page_path: location.pathname });
    return;
  }
  const link = e.target?.closest?.("a[href]");
  if (!link) return;
  const href = link.getAttribute("href") || "";
  if (href.includes("aff_id=1178783")) {
    gtag("event", "affiliate_click", { partner: "tradingview", link_url: href });
  } else if (href.includes("mg7UmOOAw1")) {
    gtag("event", "affiliate_click", { partner: "mexc", link_url: href });
  } else if (href.includes("myrealt.rip/")) {
    gtag("event", "affiliate_click", { partner: "myrealtrip", link_url: href });
  } else if (href.includes("affiliate.klook.com/")) {
    gtag("event", "affiliate_click", { partner: "klook", link_url: href });
  }
});

document.addEventListener("submit", (e) => {
  if (e.target?.matches?.("[data-partner-form]")) {
    gtag("event", "partner_inquiry_submit", { page_path: location.pathname });
  }
});
