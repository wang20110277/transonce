// Studio 工作台形态切换器：Web / Android / iOS 三形态。
//   - 自动识别：workdir 变化时后端 detect_project_type 返回 studioForm，
//     恰好等于当前形态则不覆盖（用户手动改过就尊重）；
//   - 手动覆盖：点按钮即切（写 localStorage 持久化——重开 APP 记住偏好，
//     与侧栏/折叠状态同一模式）。
//   - 形态只影响预览面板与运行命令（编辑器/文件树/git/终端/SSH 不动）。
import { useEffect, useState } from "react";
import { Globe, Smartphone, Apple } from "lucide-react";
import { api } from "../../services/api";

export type StudioForm = "web" | "android" | "ios";

const STORAGE_KEY = "transonce.localworkbench.form";

const FORMS: { id: StudioForm; label: string; icon: typeof Globe; title: string }[] = [
  { id: "web", label: "Web", icon: Globe, title: "Web 前端工作台（npm dev server 预览）" },
  { id: "android", label: "Android", icon: Smartphone, title: "Android 工作台（Flutter/原生，设备镜像或 Web 壳预览）" },
  { id: "ios", label: "iOS", icon: Apple, title: "iOS 工作台（Flutter/Xcode，模拟器镜像或 Web 壳预览）" },
];

export function FormSwitcher({
  tid,
  root,
  form,
  onChange,
}: {
  tid: string;
  root: string | null;
  form: StudioForm;
  onChange: (form: StudioForm) => void;
}) {
  const [detected, setDetected] = useState<string | null>(null);
  const [manual, setManual] = useState(false);

  // 项目类型识别（workdir 变化即重识别）：识别形态 ≠ 当前形态且用户未手动
  // 覆盖过 → 自动切过去（切 Flutter/iOS 项目自动换面板的「无缝」手感）。
  useEffect(() => {
    if (!tid || !root) {
      setDetected(null);
      return;
    }
    api.workspace.projectType(tid, root)
      .then((info) => {
        setDetected(info.studioForm);
        if (!manual && info.studioForm !== form) onChange(info.studioForm);
      })
      .catch(() => setDetected(null));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [tid, root]);

  // root 清空/切换后重新允许自动识别（上一目录的手动选择不带到新目录）。
  useEffect(() => {
    setManual(false);
  }, [root]);

  // 持久化：挂载时读偏好，切换时写。
  useEffect(() => {
    const saved = localStorage.getItem(STORAGE_KEY) as StudioForm | null;
    if (saved === "web" || saved === "android" || saved === "ios") onChange(saved);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const pick = (next: StudioForm) => {
    setManual(true);
    onChange(next);
    localStorage.setItem(STORAGE_KEY, next);
  };

  return (
    <div className="flex items-center rounded-lg border p-0.5 text-xs shrink-0">
      {FORMS.map((f) => {
        const Icon = f.icon;
        return (
          <button
            key={f.id}
            onClick={() => pick(f.id)}
            title={f.title + (detected === f.id && manual ? "（已按项目识别可自动切换）" : "")}
            className={`flex items-center gap-1 rounded-md px-2 py-1 transition-colors ${form === f.id ? "bg-primary text-primary-foreground" : "text-muted-foreground hover:text-foreground"}`}
          >
            <Icon className="w-3.5 h-3.5" /> {f.label}
          </button>
        );
      })}
    </div>
  );
}
