// The QR code that Saudi simplified invoices carry (ZATCA, first phase).
import qrcode from "../vendor/qrcode.js";

// Five fields, each as tag + length + UTF-8 text, then base64: seller, VAT number, time, total with VAT, VAT.
export function zatcaCode({ name, vat_number }, created, total, vat) {
  const bytes = [name, vat_number, new Date(created * 1000).toISOString().replace(/\.\d+/, ""), total, vat].flatMap((value, i) => {
    const text = [...new TextEncoder().encode(value)];
    return [i + 1, text.length, ...text];
  });
  return btoa(String.fromCharCode(...bytes));
}

// Returns the QR code as SVG text
export function qrSvg(text) {
  const code = qrcode(0, "M");
  code.addData(text);
  code.make();
  return code.createSvgTag({ cellSize: 4, margin: 0, scalable: true });
}
