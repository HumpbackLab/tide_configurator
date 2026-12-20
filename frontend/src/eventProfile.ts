export type UvcPhaseStatus = {
  live_profile: string;
  phase_status: "idle" | "measuring" | "locked" | "fallback" | "failed";
};

export type EventProfile = "events50" | "events210";

export function eventProfile(program?: string, profile?: string): EventProfile | undefined {
  if (program === "uvc" && (profile === "events50" || profile === "events210")) return profile;
}

export function eventMessage(status: UvcPhaseStatus, selected?: EventProfile): string | undefined {
  if (status.phase_status === "measuring") {
    if (selected === "events210") return "正在切换到 210 fps 双目模拟事件，USB 可能短暂重连。";
    if (selected === "events50") return "正在测光并启动双目模拟事件，USB 可能短暂重连。";
    return;
  }
  if (status.live_profile === "events210") {
    if (status.phase_status !== "idle") return "210 fps 双目模拟事件未就绪，请检查设备 UVC 日志。";
    return "210 fps 双目模拟事件已启动，采用固定曝光和高速双目同步。白色表示变亮，黑色表示变暗，灰色表示无事件。";
  }
  if (selected === "events210" && status.phase_status === "failed")
    return "210 fps 双目模拟事件启动失败，请检查固件版本和 UVC 日志。";
  if (status.live_profile === "events50") {
    if (status.phase_status === "locked") return "50 fps 双目模拟事件已启动，灯光已锁相。白色表示变亮，黑色表示变暗，灰色表示无事件。";
    if (status.phase_status === "fallback") return "50 fps 双目模拟事件已启动，未锁相，自动曝光仍在运行。";
    return "50 fps 双目模拟事件正在运行，锁相状态未确认。";
  }
  if (selected === "events50" && status.phase_status === "failed")
    return "50 fps 双目模拟事件启动失败，请查看设备 UVC 日志。";
}
