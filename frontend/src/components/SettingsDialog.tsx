import { useState } from "react";
import { DEFAULT_MODEL, type Settings } from "../settings";

interface Props {
  initial: Settings;
  onSave: (s: Settings) => void;
  onClose: () => void;
}

export default function SettingsDialog({ initial, onSave, onClose }: Props) {
  const [model, setModel] = useState(initial.model);

  return (
    <div className="overlay" role="dialog" aria-modal="true" aria-labelledby="settings-title">
      <div className="card dialog">
        <h2 id="settings-title">Model settings</h2>
        <label>
          Gemini model id
          <input value={model} onChange={(e) => setModel(e.target.value)} spellCheck={false} />
          <small className="muted">For example gemini-3.1-flash-lite (fast) or gemini-3.5-flash.</small>
        </label>
        <div className="row">
          <span className="spacer" />
          <button type="button" onClick={onClose}>
            Cancel
          </button>
          <button
            type="button"
            className="primary"
            onClick={() => onSave({ model: model.trim() || DEFAULT_MODEL })}
          >
            Save
          </button>
        </div>
      </div>
    </div>
  );
}
