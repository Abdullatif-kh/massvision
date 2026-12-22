// What the sales of the last weeks say about the next days. Pure arithmetic without any page: tested by tools/test_forecast.mjs.
//
// Input: lines of /api/sales/summary, [days ago, hour, product, grams, SAR, sales]. Everything here is an average a shopkeeper could check on
// paper: how much of this product was sold on the last Thursdays (newer ones count more), mixed with its average day.

export const MIN_DAYS = 7, WEEKS = 8;

export function history(lines, firstSale, now = Date.now() / 1000) {
  const span = firstSale ? Math.min(WEEKS * 7, Math.floor(midnightOf(now) - midnightOf(firstSale))) : 0;           // full days with this shop open, without today
  const grams = {}, value = {}, hours = Array.from({ length: 7 }, () => Array(24).fill(0)), today = new Date(now * 1000).getDay();
  for (const [ago, hour, product, g, sar, n] of lines) {
    (grams[product] ??= {})[ago] = (grams[product]?.[ago] || 0) + g;
    (value[product] ??= {})[ago] = (value[product]?.[ago] || 0) + sar;
    if (ago > 0) hours[weekday(today, ago)][hour] += n;
  }
  return { span, grams, value, hours, today, hour: new Date(now * 1000).getHours() };
}
const midnightOf = t => { const d = new Date(t * 1000); return Math.round((d - d.getTimezoneOffset() * 6e4) / 864e5 - .5 + 1e-9); };
const weekday = (today, ago) => ((today - ago) % 7 + 7) % 7;

// Expected grams on one day. `ago` 0 = today, -1 = tomorrow. Only days before `from` are used, so the past can be predicted too, to see how good it is.
export function expected(h, product, ago, from = 1) {
  const sold = h.grams[product] || {};
  let sum = 0, days = 0, same = 0, weight = 0;
  for (let d = from; d < from + 28 && d <= h.span; d++) { sum += sold[d] || 0; days++; }
  if (!days) return 0;
  const average = sum / days;
  for (let d = ago + 7, w = 4; d <= h.span && w > 0; d += 7) if (d >= from) { same += (sold[d] || 0) * w; weight += w; w--; }
  if (weight < 7) return average;                                                                               // fewer than two such weekdays
  const trust = weight * .09;                                                                                   // four of them say more than two
  return trust * same / weight + (1 - trust) * average;
}

// How far off this method would have been on the last seven days, as a share of what was sold. null: not enough days to tell.
export function error(h) {
  if (h.span < 14) return null;
  let off = 0, all = 0;
  for (const p of Object.keys(h.grams)) for (let d = 1; d <= 7; d++) { const real = h.grams[p][d] || 0; off += Math.abs(real - expected(h, p, d, d + 1)); all += real; }
  return all ? off / all : null;
}

// For every product: a normal day, when the stock ends, and how much to buy for the next `days` days (with 10% spare)
export function plan(h, products, days) {
  return products.filter(p => p.active && h.grams[p.id]).map(p => {
    const rest = Math.max(0, expected(h, p.id, 0) - (h.grams[p.id][0] || 0)), next = Array.from({ length: 21 }, (_, i) => expected(h, p.id, -1 - i));
    const daily = next.slice(0, 7).reduce((a, b) => a + b, 0) / 7, counted = p.stock_g != null, stock = Math.max(0, p.stock_g || 0);
    let ends = null;
    if (counted && daily > 0) { let left = stock - rest; ends = left <= 0 ? 0 : next.findIndex(g => (left -= g) <= 0) + 1 || null; }
    const need = rest + next.slice(0, days).reduce((a, b) => a + b, 0) * 1.1 - stock;
    return { id: p.id, name: p.name, daily, stock: counted ? stock : null, ends, buy: counted ? Math.max(0, Math.ceil(need / 500) * 500) : null };
  }).filter(p => p.daily >= 20).sort((a, b) => (a.ends ?? 99) - (b.ends ?? 99) || b.daily - a.daily);
}

// The last seven full days against the seven before
export function changes(h, products) {
  const week = (list, a, b) => { let s = 0; for (let d = a; d <= b; d++) s += list?.[d] || 0; return s; };
  return products.filter(p => p.active).map(p => ({ id: p.id, name: p.name, now: week(h.value[p.id], 1, 7), before: week(h.value[p.id], 8, 14), sold: Math.min(...Object.keys(h.grams[p.id] || {}).map(Number)) }));
}

// Busiest weekday, weakest open weekday, and the hours that bring half of all customers
export function rhythm(h) {
  const byDay = h.hours.map(row => row.reduce((a, b) => a + b, 0)), byHour = Array.from({ length: 24 }, (_, i) => h.hours.reduce((a, row) => a + row[i], 0)), all = byHour.reduce((a, b) => a + b, 0);
  if (!all) return null;
  let best = [0, 23];
  for (let a = 0; a < 24; a++) for (let b = a, n = 0; b < 24; b++) { n += byHour[b]; if (n >= all / 2) { if (b - a < best[1] - best[0]) best = [a, b]; break; } }
  const open = byDay.map((n, d) => [n, d]).filter(([n]) => n);
  return { byDay, byHour, busiest: open.reduce((a, b) => b[0] > a[0] ? b : a)[1], quietest: open.reduce((a, b) => b[0] < a[0] ? b : a)[1], hours: best };
}
