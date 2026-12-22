"use strict";

const address = document.querySelector("#address");
const links = document.querySelectorAll("nav a");
const error = document.querySelector("#error");

function refreshLinks() {
  const routes = appLinks(address.value);
  error.hidden = Boolean(routes);
  address.setAttribute("aria-invalid", String(!routes));
  for (const link of links) {
    if (routes) link.href = routes[link.dataset.route];
    else link.removeAttribute("href");
  }
}

if (appLinks(location.origin)) address.value = location.origin;
address.addEventListener("input", refreshLinks);
refreshLinks();
