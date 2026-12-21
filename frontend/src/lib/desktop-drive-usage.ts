import type { DesktopDriveSessionUsage } from "./desktop-drive-contracts";

export const tokens = new Intl.NumberFormat("en", { notation: "compact", maximumFractionDigits: 1 });

export function dollars(value: number): string {
  if (value > 0 && value < 0.0001) return "<$0.0001";
  return "$" + value.toFixed(value > 0 && value < 0.01 ? 4 : 2);
}

export function usageLabel(row: DesktopDriveSessionUsage): string {
  const parts = [row.calls === 1 ? "1 call" : `${String(row.calls)} calls`];
  if (row.total_tokens) parts.push(tokens.format(row.total_tokens).toLowerCase() + " tok");
  if (row.priced_calls) parts.push(dollars(row.cost_usd) + (row.is_local ? " local" : ""));
  if (row.unpriced_calls) parts.push(`+${String(row.unpriced_calls)} unpriced`);
  return parts.join(" · ");
}
