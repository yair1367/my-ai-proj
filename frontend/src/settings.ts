export interface Settings {
  model: string;
}

export const DEFAULT_MODEL = "gemini-3.1-flash-lite";

const MODEL_STORAGE = "chat.model";
const OLD_KEY_STORAGE = "chat.geminiKey"; // from an earlier version that asked users for a key

/** The model id is remembered in this browser. The app never asks for or stores an API key:
 *  the server uses its own. */
export function loadSettings(): Settings {
  try {
    sessionStorage.removeItem(OLD_KEY_STORAGE);
    return { model: localStorage.getItem(MODEL_STORAGE) || DEFAULT_MODEL };
  } catch {
    return { model: DEFAULT_MODEL };
  }
}

export function saveSettings(s: Settings): void {
  try {
    localStorage.setItem(MODEL_STORAGE, s.model);
  } catch {
    /* storage unavailable (private mode): the choice just lasts for this page view */
  }
}
