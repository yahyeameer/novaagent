/* Turning the runtime's ids into names a person would recognise.
 *
 * The catalogue ships ids ("hugging_face", "clickup") and a description that already spells
 * the product properly. Reading the casing from there means "ClickUp" and "PayPal" come out
 * right without a table of brand names to keep up to date here. */

const escaped = (text: string) => text.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");

const spelledIn = (text: string, words: string[]) =>
  text.match(new RegExp(`(?<![\\w])${words.map(escaped).join("[ .-]?")}(?![\\w])`, "i"))?.[0];

export function spelled(id: string, description = "") {
  const words = id.split(/[-_ ]+/).filter(Boolean);
  const whole = spelledIn(description, words);
  if (whole) return whole;
  return words
    .map((word) => spelledIn(description, [word]) ?? word[0].toUpperCase() + word.slice(1))
    .join(" ");
}

const ACRONYMS = new Set(["ui", "tts", "api", "cli", "sms", "acp"]);

/** "code_execution" → "Code execution". For capabilities, which are words, not brands. */
export function phrase(id: string) {
  const text = id.split(/[-_]+/)
    .map((word) => (ACRONYMS.has(word) ? word.toUpperCase() : word)).join(" ");
  return text[0].toUpperCase() + text.slice(1);
}

export function initials(name: string) {
  const words = name.split(/[^\p{L}\p{N}]+/u).filter(Boolean);
  return (words.length > 1 ? words[0][0] + words[1][0] : name.slice(0, 2)).toUpperCase();
}
