// The local page: shows Home Assistant and Music Assistant in frames that cannot leave this
// computer, and says what was stopped.
"use strict";

const SERVICES = __SERVICES__;
const MAX_HOSTS = 50;

const TEXTS = {
  de: {
    title: "Verwaltung zu Hause",
    services: "Dienste",
    restart: "Zur Startseite des Dienstes",
    stopped: "Verhinderte Abrufe",
    explained:
      "Diese Adressen liegen ausserhalb dieses Computers. Eine Seite wollte etwas von dort laden und durfte es nicht.",
    outside: "Der Link führt aus diesem Computer hinaus und wurde nicht geöffnet: ",
  },
  en: {
    outside: "This link leads away from this computer and was not opened: ",
  },
};
const language = navigator.language.toLowerCase().startsWith("de") ? "de" : "en";
const texts = TEXTS[language];

const notice = document.getElementById("notice");
const frames = Object.fromEntries(Object.keys(SERVICES).map((name) => [name, document.getElementById(name)]));
const hosts = new Set();
let current = "";

/** Show a service. With an address, go there; without one, leave the frame where it is. */
function show(name, address) {
  const frame = frames[name];
  if (address || !frame.src) {
    frame.src = address ?? `${SERVICES[name]}/`;
  }
  current = name;
  for (const [other, element] of Object.entries(frames)) {
    element.hidden = other !== name;
  }
  for (const button of document.querySelectorAll("[data-show]")) {
    if (button.dataset.show === name) {
      button.setAttribute("aria-current", "page");
    } else {
      button.removeAttribute("aria-current");
    }
  }
  // Keeps the choice for a reload, without the path: that can contain a sign-in code.
  history.replaceState(null, "", `#${name}`);
}

/** The service an address belongs to, or nothing if it is not one of the two. */
function serviceOf(address) {
  try {
    const { origin } = new URL(address);
    return Object.keys(SERVICES).find((name) => SERVICES[name] === origin);
  } catch {
    return undefined;
  }
}

function stopped(host) {
  if (hosts.has(host) || hosts.size >= MAX_HOSTS) {
    return;
  }
  hosts.add(host);
  const item = document.createElement("li");
  item.textContent = host;
  document.getElementById("hosts").append(item);
  document.getElementById("count").textContent = String(hosts.size);
}

/** What the gateway put behind the # when a browser opened a service by itself. */
function start() {
  const [, name, path] = /^#([a-z-]+)(\/.*)?$/.exec(location.hash) ?? [];
  if (!Object.hasOwn(SERVICES, name ?? "")) {
    show("home-assistant");
    return;
  }
  const address = SERVICES[name] + (path ?? "/");
  show(name, serviceOf(address) === name ? address : undefined);
}

window.addEventListener("message", (event) => {
  const message = event.data?.pebbo;
  if (!message || !Object.values(SERVICES).includes(event.origin)) {
    return;
  }
  if (message.kind === "open") {
    const name = serviceOf(message.url);
    if (name) {
      notice.textContent = "";
      show(name, message.url);
    }
  } else if (message.kind === "outside") {
    notice.textContent = texts.outside + String(message.host).slice(0, 200);
  } else if (message.kind === "done") {
    // One service finished its sign-in in the other one's frame. Go back to who asked for it.
    const from = Object.keys(frames).find((name) => frames[name].contentWindow === event.source);
    const asked = serviceOf(event.origin);
    if (from && from !== asked) {
      frames[from].src = `${SERVICES[from]}/`;
      show(asked);
    }
  } else if (message.kind === "blocked") {
    stopped(String(message.host).slice(0, 200));
  }
});

// A frame that was led away from this computer: the policy of this page stops that.
document.addEventListener("securitypolicyviolation", (event) => {
  let host = event.blockedURI;
  try {
    host = new URL(host).host || host;
  } catch {
    // Not an address.
  }
  stopped(host);
  notice.textContent = texts.outside + host;
});

document.documentElement.lang = language;
for (const element of document.querySelectorAll("[data-text]")) {
  element.textContent = texts[element.dataset.text] ?? element.textContent;
}
for (const element of document.querySelectorAll("[data-label]")) {
  element.setAttribute("aria-label", texts[element.dataset.label] ?? element.getAttribute("aria-label"));
}
for (const button of document.querySelectorAll("[data-show]")) {
  button.addEventListener("click", () => {
    notice.textContent = "";
    show(button.dataset.show);
  });
}
document.getElementById("restart").addEventListener("click", () => {
  notice.textContent = "";
  show(current, `${SERVICES[current]}/`);
});
window.addEventListener("hashchange", start);
start();
