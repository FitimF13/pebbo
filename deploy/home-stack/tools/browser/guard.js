// Runs before anything else in every page of Home Assistant and Music Assistant that the
// local page shows. The policy the gateway sends is what stops requests. This script closes
// what a policy cannot express in every browser and says what was stopped.
(() => {
  "use strict";
  const PAGE = "__PAGE__";
  const SERVICES = Object.values(__SERVICES__);

  const tell = (message) => window.top.postMessage({ pebbo: message }, PAGE);

  // A direct connection between browsers (WebRTC) asks servers on the internet for its own
  // address, and Chromium follows no policy for that. Home Assistant and Music Assistant both
  // look for it by this name and do without if it is missing.
  for (const name of ["RTCPeerConnection", "webkitRTCPeerConnection"]) {
    delete window[name];
  }

  // New windows would leave the frame and with it the local page's policy. The frame's sandbox
  // forbids them; this passes the wish on, so that the local page can show the address itself.
  const pass = (address) => {
    let url;
    try {
      url = new URL(address, document.baseURI);
    } catch {
      return;
    }
    if (SERVICES.includes(url.origin)) {
      tell({ kind: "open", url: url.href });
    } else {
      tell({ kind: "outside", host: url.host || url.protocol });
    }
  };

  window.open = (address) => {
    if (address) {
      pass(address);
    }
    return null;
  };

  // How a sign-in started by the other service says that it is done. A frame cannot close.
  window.close = () => tell({ kind: "done" });

  const follow = (event) => {
    const link = event.composedPath().find((node) => node instanceof Element && node.matches("a[href], area[href]"));
    if (!link || event.button > 1) {
      return;
    }
    const url = new URL(link.href.baseVal ?? link.href, document.baseURI);
    if (["blob:", "data:", "javascript:"].includes(url.protocol)) {
      return; // Downloads and buttons made by the page itself.
    }
    const here = url.origin === location.origin;
    const elsewhere = !["", "_self"].includes(link.getAttribute("target") ?? "");
    const newWindow = event.button === 1 || event.ctrlKey || event.metaKey || event.shiftKey || elsewhere;
    if (here && (!newWindow || link.hasAttribute("download"))) {
      return;
    }
    event.preventDefault();
    pass(url.href);
  };
  window.addEventListener("click", follow, true);
  window.addEventListener("auxclick", follow, true);

  const told = new Set();
  window.addEventListener(
    "securitypolicyviolation",
    (event) => {
      let host = event.blockedURI;
      try {
        host = new URL(event.blockedURI).host || host;
      } catch {
        // Not an address but a word such as "inline".
      }
      if (event.disposition === "enforce" && !told.has(host)) {
        told.add(host);
        tell({ kind: "blocked", host }); // Only the host. The rest can say what someone looks at.
      }
    },
    true,
  );
})();
