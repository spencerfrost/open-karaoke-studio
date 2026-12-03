/** Compare for a sort: strings by locale, everything else as numbers. */
export function compareBy(
  a: string | number,
  b: string | number,
  direction: "asc" | "desc",
): number {
  const result =
    typeof a === "string" && typeof b === "string"
      ? a.localeCompare(b, undefined, { sensitivity: "base" })
      : Number(a) - Number(b);
  return direction === "asc" ? result : -result;
}
