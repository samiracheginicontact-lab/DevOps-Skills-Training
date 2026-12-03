const cart = new Map();
let products = [];
let checkingOut = false;
const money = cents => new Intl.NumberFormat('en-US', {style: 'currency', currency: 'USD'}).format(cents / 100);
const element = (tag, text, className) => {
  const node = document.createElement(tag);
  if (text !== undefined) node.textContent = text;
  if (className) node.className = className;
  return node;
};
async function request(path, options) {
  const response = await fetch(path, options);
  if (!response.ok) {
    let detail;
    try { detail = (await response.json()).detail; } catch (_) { /* Proxy may return HTML. */ }
    throw new Error(typeof detail === 'string' ? detail : `Service unavailable (${response.status}). Please try again.`);
  }
  return response.json();
}
function notice(message, error = false) {
  const node = document.querySelector('#notice');
  node.textContent = message;
  node.className = message ? (error ? 'notice error' : 'notice') : '';
}
function renderCart() {
  const container = document.querySelector('#basket-items');
  container.replaceChildren();
  let total = 0, count = 0;
  for (const [id, quantity] of cart) {
    const product = products.find(p => p.id === id);
    total += product.price_cents * quantity;
    count += quantity;
    const row = element('div', undefined, 'basket-row');
    const info = element('div');
    info.append(element('strong', product.name), element('small', `${quantity} × ${money(product.price_cents)}`));
    const remove = element('button', 'Remove', 'remove');
    remove.type = 'button';
    remove.disabled = checkingOut;
    remove.setAttribute('aria-label', `Remove ${product.name} from basket`);
    remove.onclick = () => { cart.delete(id); renderCart(); };
    row.append(info, remove);
    container.append(row);
  }
  if (!count) container.append(element('p', 'A good place for your next little find.', 'muted'));
  document.querySelector('#basket-count').textContent = `${count} item${count === 1 ? '' : 's'}`;
  document.querySelector('#basket-total').textContent = money(total);
  document.querySelector('#checkout').disabled = checkingOut || count === 0;
  document.querySelector('#checkout').textContent = checkingOut ? 'Placing order…' : 'Place order';
  document.querySelectorAll('.add-product').forEach(button => { button.disabled = checkingOut; });
}
async function loadProducts() {
  try {
    products = await request('/api/catalog/products');
    const container = document.querySelector('#products');
    container.replaceChildren();
    for (const product of products) {
      const card = element('article', undefined, 'product');
      const art = element('div', product.symbol, `product-art ${product.color}`);
      art.setAttribute('aria-hidden', 'true');
      card.append(art, element('p', product.category, 'category'), element('h3', product.name));
      const bottom = element('div', undefined, 'product-bottom');
      const add = element('button', '+ Add', 'add-product');
      add.setAttribute('aria-label', `Add ${product.name} to basket`);
      add.onclick = () => {
        const quantity = cart.get(product.id) || 0;
        if (quantity >= 20) { notice('You can add up to 20 of each product.', true); return; }
        cart.set(product.id, quantity + 1);
        renderCart();
      };
      bottom.append(element('strong', money(product.price_cents)), add);
      card.append(bottom);
      container.append(card);
    }
  } catch (error) {
    const retry = element('button', 'Retry loading collection');
    retry.onclick = loadProducts;
    document.querySelector('#products').replaceChildren(element('p', error.message), retry);
  }
}
async function refreshOrders() {
  try {
    const orders = await request('/api/orders');
    const body = document.querySelector('#orders');
    body.replaceChildren();
    if (!orders.length) {
      const cell = element('td', 'Your first order starts here. Add a little something to your basket.', 'empty');
      cell.colSpan = 5;
      const row = element('tr'); row.append(cell); body.append(row);
    }
    for (const order of orders) {
      const row = element('tr');
      const id = element('td', `#${order.id.slice(0, 8)}`, 'order-id'); id.title = order.id;
      const status = element('td');
      status.append(element('span', order.status === 'completed' ? 'Completed' : 'Pending', `status ${order.status}`));
      row.append(id, element('td', order.items.map(i => `${i.quantity} × ${i.name}`).join(', ')), element('td', money(order.total_cents)), element('td', new Date(order.created_at).toLocaleTimeString([], {hour: '2-digit', minute: '2-digit'})), status);
      body.append(row);
    }
    document.querySelector('#refresh-status').textContent = 'Updates every 2 seconds';
  } catch (_) {
    document.querySelector('#refresh-status').textContent = 'Order service unavailable · reconnecting…';
  } finally { setTimeout(refreshOrders, 2000); }
}
document.querySelector('#checkout').onclick = async () => {
  checkingOut = true; renderCart(); notice('');
  try {
    const order = await request('/api/orders', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({items: [...cart].map(([product_id, quantity]) => ({product_id, quantity}))})});
    cart.clear();
    notice(`Order #${order.id.slice(0, 8)} is on its way. Watch its status below.`);
  } catch (error) { notice(error.message, true); }
  finally { checkingOut = false; renderCart(); }
};
loadProducts();
refreshOrders();
