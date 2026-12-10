export type Language = "en" | "nl" | "de";

export function isLanguage(value: unknown): value is Language {
  return value === "en" || value === "nl" || value === "de";
}

export function browserLanguage(tags: readonly string[]): Language {
  for (const tag of tags) {
    const language = tag.toLowerCase().split("-")[0];
    if (isLanguage(language)) return language;
  }
  return "en";
}

export function requestLanguage(header: string | null): Language {
  const preferences = (header ?? "").split(",").map((entry) => {
    const [tag = "", weight] = entry.trim().split(/\s*;\s*q=/i);
    return { tag, quality: weight === undefined ? 1 : Number(weight) };
  });
  return browserLanguage(preferences
    .filter(({ quality }) => quality > 0 && quality <= 1)
    .sort((a, b) => b.quality - a.quality)
    .map(({ tag }) => tag));
}
