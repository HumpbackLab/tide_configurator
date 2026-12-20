import type { VioOutputs } from "./VioOutputs";

// Keep only the mount and frame. A draft must never enable an output on reconnect.
function mount(value: VioOutputs) {
  return { output_frame: value.output_frame, mount_rpy_deg: value.mount_rpy_deg ?? null };
}

export function rememberMount(key: string, saved: VioOutputs, current: VioOutputs = saved) {
  const base = JSON.stringify(mount(saved));
  const draft = mount(current);
  const changed = base !== JSON.stringify(draft);
  try {
    if (changed) localStorage.setItem(key, JSON.stringify({ base, draft }));
    else localStorage.removeItem(key);
  } catch {
    // Device save/start still works when browser storage is disabled.
  }
  return changed;
}

export function restoreMount(key: string, saved: VioOutputs): VioOutputs {
  try {
    const item = localStorage.getItem(key);
    if (!item) return saved;
    const { base, draft } = JSON.parse(item);
    const angles = draft.mount_rpy_deg;
    // Prefer changes made on the board or by another configurator.
    if (base === JSON.stringify(mount(saved)) && ["frd", "flu"].includes(draft.output_frame)
        && (angles === null || (Array.isArray(angles) && angles.length === 3
          && angles.every(a => a === "" || (Number.isFinite(a) && Math.abs(a) <= 180))))) {
      return { ...saved, output_frame: draft.output_frame, mount_rpy_deg: angles };
    }
    localStorage.removeItem(key);
  } catch {
    // Missing or invalid drafts fall back to the configuration read from the device.
  }
  return saved;
}
