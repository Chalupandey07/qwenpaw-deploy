// ModelSelector.tsx — Drop-in React component for QwenPaw Console (`console/src/`).
// Implements §1.2 visual redesign while keeping 100% of models, providers,
// and the nested Thinking intensity dropdown inside the same popover.

import React, { useMemo, useState } from "react";

export interface ModelEntry {
  providerId: string;
  providerLabel: string;
  id: string;
  name: string;
  free?: boolean;
  contextWindow?: string;
  supportsVision?: boolean;
  supportsTools?: boolean;
  isDefault?: boolean;
}

export interface ModelSelectorProps {
  models: ModelEntry[];
  selectedModelId: string;
  onSelectModel: (providerId: string, modelId: string) => void;
  thinkingLevel: string;
  thinkingOptions?: string[];
  onChangeThinking: (level: string) => void;
}

export const ModelSelector: React.FC<ModelSelectorProps> = ({
  models,
  selectedModelId,
  onSelectModel,
  thinkingLevel,
  thinkingOptions = ["Default", "Off", "Low", "Medium", "High", "XHigh"],
  onChangeThinking,
}) => {
  const [open, setOpen] = useState(false);

  const grouped = useMemo(() => {
    const map = new Map<string, { label: string; items: ModelEntry[] }>();
    for (const m of models) {
      const grp = map.get(m.providerId) || { label: m.providerLabel || m.providerId, items: [] };
      grp.items.push(m);
      map.set(m.providerId, grp);
    }
    return Array.from(map.entries());
  }, [models]);

  const current = models.find((m) => m.id === selectedModelId) || models[0];

  return (
    <div className="rk-model-selector" style={{ position: "relative", display: "inline-block" }}>
      <button
        type="button"
        className="rk-model-trigger"
        onClick={() => setOpen((v) => !v)}
        aria-expanded={open}
        aria-label="Model and thinking selector"
      >
        <span className="rk-model-dot" aria-hidden="true" />
        <span className="rk-model-current-name">{current ? current.name : "Select model"}</span>
        <span className="rk-model-badge">{thinkingLevel}</span>
      </button>

      {open && (
        <div className="rk-model-popover" role="dialog" aria-label="Choose model and thinking level">
          <div className="rk-thinking-row">
            <span className="rk-model-group-title">Thinking</span>
            <div className="rk-thinking-pills">
              {thinkingOptions.map((opt) => (
                <button
                  key={opt}
                  type="button"
                  className={`rk-thinking-pill${thinkingLevel === opt ? " active" : ""}`}
                  onClick={() => onChangeThinking(opt)}
                >
                  {opt}
                </button>
              ))}
            </div>
          </div>

          <div className="rk-model-groups">
            {grouped.map(([providerId, grp]) => (
              <div key={providerId} className="rk-model-group">
                <div className="rk-model-group-title">{grp.label}</div>
                {grp.items.map((m) => {
                  const active = m.id === selectedModelId;
                  return (
                    <button
                      key={`${m.providerId}:${m.id}`}
                      type="button"
                      className={`rk-model-option${active ? " active" : ""}`}
                      onClick={() => {
                        onSelectModel(m.providerId, m.id);
                        setOpen(false);
                      }}
                    >
                      <div className="rk-model-option-main">
                        <span className="rk-model-option-name">{m.name}</span>
                        {m.isDefault && <span className="rk-model-badge default">Default</span>}
                      </div>
                      <div className="rk-model-badges">
                        <span className="rk-model-badge">{m.free ? "Free" : "Paid"}</span>
                        {m.contextWindow && <span className="rk-model-badge">{m.contextWindow}</span>}
                        {m.supportsVision && <span className="rk-model-badge">Vision</span>}
                        {m.supportsTools && <span className="rk-model-badge">Tools</span>}
                      </div>
                    </button>
                  );
                })}
              </div>
            ))}
          </div>
        </div>
      )}
    </div>
  );
};
