const filters = document.querySelector(".filters");
if (filters) {
  filters.hidden = false;
  const cards = [...document.querySelectorAll("[data-route]")];
  for (const button of filters.querySelectorAll("button")) {
    button.addEventListener("click", () => {
      const route = button.dataset.filter;
      for (const item of filters.querySelectorAll("button")) {
        item.setAttribute("aria-pressed", String(item === button));
      }
      for (const card of cards) {
        card.hidden = route !== "all" && route !== card.dataset.route;
      }
      document.querySelector("#no-results").hidden = cards.some(card => !card.hidden);
    });
  }
}
