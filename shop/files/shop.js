// The little script of the shop. The pages work the usual way: forms, links and a few requests to the API.
const find = (what) => document.querySelector(what);
const send = (path, body) => fetch(path, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) }).then((answer) => answer.json());

function paint() { document.documentElement.classList.toggle("dark", localStorage.theme === "dark"); }
find("#theme").onclick = () => { localStorage.theme = localStorage.theme === "dark" ? "light" : "dark"; paint(); };

function tell(text) {
  const toast = find(".toast");
  toast.textContent = text;
  toast.hidden = false;
  clearTimeout(tell.later);
  tell.later = setTimeout(() => { toast.hidden = true; }, 4000);
}

// Put something in the cart, on the list or on the page of a product.
for (const form of document.querySelectorAll(".add")) form.onsubmit = async (event) => {
  event.preventDefault();
  const cart = await send("/api/cart", { product_id: Number(form.dataset.id), count: Number(form.elements.count?.value ?? 1) });
  if (cart.error) return tell(cart.error);
  find(".count").textContent = cart.count;
  tell(`${form.dataset.name} is in your cart`);
};

// Find, filter and sort the products.
const list = find(".products");
if (list) {
  const all = [...list.children], search = find("#search"), sort = find("#sort");
  let kind = "All";
  const show = () => {
    const by = { price: (a, b) => a.dataset.price - b.dataset.price, name: (a, b) => a.dataset.name.localeCompare(b.dataset.name) }[sort.value];
    list.append(...(by ? [...all].sort(by) : all));
    for (const product of all) product.hidden = !(kind === "All" || product.dataset.kind === kind) || !product.dataset.name.toLowerCase().includes(search.value.trim().toLowerCase());
    const left = all.filter((product) => !product.hidden).length;
    find("#left").textContent = left ? `${left} ${left === 1 ? "product" : "products"}` : "Nothing fits. Try another word";
  };
  for (const button of document.querySelectorAll(".kinds button")) button.onclick = () => {
    kind = button.textContent;
    document.querySelectorAll(".kinds button").forEach((other) => other.setAttribute("aria-pressed", other === button));
    show();
  };
  search.oninput = sort.onchange = show;
  find("#filters").onclick = () => find(".tools").classList.toggle("open");
  show();
}

// Reviews come a moment later, as on many pages.
const reviews = find("#reviews");
if (reviews) {
  fetch(`/api/products/${reviews.dataset.id}/reviews`).then((answer) => answer.json()).then(({ items }) => {
    reviews.replaceChildren(...items.map((item) => {
      const review = document.createElement("div"), stars = document.createElement("div"), text = document.createElement("p"), by = document.createElement("small");
      review.className = "review"; stars.className = "stars"; by.className = "quiet";
      stars.textContent = "★".repeat(item.stars); text.textContent = item.text; by.textContent = item.name;
      review.append(stars, text, by);
      if (item.photo) review.append(Object.assign(new Image(), { src: item.photo, alt: `Photo of ${item.name}` }));
      return review;
    }));
  });
  const text = find("#review-text");
  text.oninput = () => { find("#letters").textContent = `${200 - text.value.length} characters left`; };
}

for (const field of document.querySelectorAll(".line input[name=count]")) field.onchange = () => field.form.submit();

const terms = find("#terms");
if (terms) terms.onchange = () => { find("#place").disabled = !terms.checked; };

const rename = find("#rename");
if (rename) {
  const greet = () => { if (sessionStorage.nickname) find("#greeting").textContent = `Hello, ${sessionStorage.nickname}`; };
  rename.onclick = () => { const name = prompt("What should we call you?"); if (name) { sessionStorage.nickname = name; greet(); } };
  greet();
}
