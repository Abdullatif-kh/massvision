// EAN-13 barcodes for the price label.
// Shops print goods sold by weight with a "variable" code that starts with 2 and carries the price, so any till can read the total:
// The product number is the code of the shop's own sales program when that has up to five digits: then the till finds the product by itself.
//   21 | product (5 digits) | total in halalas (5 digits) | check digit

const LEFT = ["0001101", "0011001", "0010011", "0111101", "0100011", "0110001", "0101111", "0111011", "0110111", "0001011"];
const PARITY = ["LLLLLL", "LLGLGG", "LLGGLG", "LLGGGL", "LGLLGG", "LGGLLG", "LGGGLL", "LGLGLG", "LGLGGL", "LGGLGL"];
const flip = s => s.replace(/./g, c => 1 - c);
const mirror = s => [...s].reverse().join("");

export function priceCode(productId, total, code = "") {
  let n = /^\d{1,5}$/.test(code || "") ? Number(code) : 0;
  if (!n) for (const c of productId) n = (n * 31 + c.charCodeAt(0)) % 100000;                         // a stable 5-digit number per product
  const body = "21" + String(n).padStart(5, "0") + String(Math.min(99999, Math.round(total * 100))).padStart(5, "0");
  const sum = [...body].reduce((a, d, i) => a + d * (i % 2 ? 3 : 1), 0);
  return body + (10 - sum % 10) % 10;
}

export function bars(code) {
  const left = [...code.slice(1, 7)].map((d, i) => PARITY[code[0]][i] === "L" ? LEFT[d] : mirror(flip(LEFT[d]))).join("");
  const right = [...code.slice(7)].map(d => flip(LEFT[d])).join("");
  return "101" + left + "01010" + right + "101";
}

export function barcodeSvg(code) {
  const path = [...bars(code)].map((b, i) => b === "1" ? `M${i} 0h1v40h-1z` : "").join("");
  return `<svg viewBox="0 0 95 40" preserveAspectRatio="none" role="img" aria-label="Barcode ${code}"><path d="${path}"/></svg>`;
}
