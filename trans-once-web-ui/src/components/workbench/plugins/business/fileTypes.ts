// 业务工作台文件类型识别——扩展名 → 类别/图标/颜色/编辑器路由的唯一来源。
// 新增格式支持 = 这里加扩展名 + editors/ 注册对应编辑器，工作台主体零改动。
import {
  FileArchive, FileAudio, FileCode2, FileImage, FileJson, FileSpreadsheet,
  FileText, FileType2, FileVideo, Presentation, BookOpen, File as FileIcon,
} from "lucide-react";
import type { ComponentType } from "react";

/** 文件类别（决定用哪个编辑器打开）。 */
export type FileKind =
  | "word"        // docx（首期：文件信息 + 下载，Office 服务接入后在线编辑）
  | "excel"       // xlsx / csv
  | "ppt"         // pptx
  | "pdf"
  | "image"
  | "markdown"
  | "text"        // txt / json / xml / yaml / 代码等 UTF-8 文本
  | "audio"
  | "video"
  | "archive"
  | "other";      // 未知格式：文件信息 + 下载

const EXT_MAP: Record<string, FileKind> = {
  // Office
  docx: "word", doc: "word", odt: "word", rtf: "word",
  xlsx: "excel", xls: "excel", csv: "excel", tsv: "excel", ods: "excel",
  pptx: "ppt", ppt: "ppt", odp: "ppt",
  // PDF
  pdf: "pdf",
  // 图片
  png: "image", jpg: "image", jpeg: "image", gif: "image", webp: "image",
  svg: "image", bmp: "image", ico: "image", avif: "image",
  // Markdown / 文本
  md: "markdown", markdown: "markdown",
  txt: "text", log: "text", json: "text", xml: "text", yaml: "text", yml: "text",
  toml: "text", ini: "text", conf: "text", env: "text", sql: "text", html: "text",
  htm: "text", css: "text", js: "text", ts: "text", tsx: "text", jsx: "text",
  py: "text", java: "text", go: "text", rs: "text", c: "text", h: "text",
  cpp: "text", sh: "text", vue: "text", swift: "text", kt: "text", dart: "text",
  // 音视频
  mp3: "audio", wav: "audio", ogg: "audio", m4a: "audio", flac: "audio", aac: "audio",
  mp4: "video", webm: "video", mov: "video", mkv: "video", avi: "video", m4v: "video",
  // 压缩包
  zip: "archive", rar: "archive", "7z": "archive", tar: "archive", gz: "archive",
  bz2: "archive", xz: "archive", tgz: "archive",
};

/** 类别 → lucide 图标。 */
export const KIND_ICON: Record<FileKind, ComponentType<{ className?: string }>> = {
  word: FileText,
  excel: FileSpreadsheet,
  ppt: Presentation,
  pdf: BookOpen,
  image: FileImage,
  markdown: FileType2,
  text: FileCode2,
  audio: FileAudio,
  video: FileVideo,
  archive: FileArchive,
  other: FileIcon,
};

/** 类别 → 主题色（Tailwind 文本色类；用于图标/标签着色，不大面积铺色）。 */
export const KIND_COLOR: Record<FileKind, string> = {
  word: "text-blue-600 dark:text-blue-400",
  excel: "text-emerald-600 dark:text-emerald-400",
  ppt: "text-orange-600 dark:text-orange-400",
  pdf: "text-red-600 dark:text-red-400",
  image: "text-violet-600 dark:text-violet-400",
  markdown: "text-sky-600 dark:text-sky-400",
  text: "text-slate-500 dark:text-slate-400",
  audio: "text-pink-600 dark:text-pink-400",
  video: "text-cyan-600 dark:text-cyan-400",
  archive: "text-amber-600 dark:text-amber-400",
  other: "text-muted-foreground",
};

/** 类别中文名（列表类型列/文件信息用）。 */
export const KIND_LABEL: Record<FileKind, string> = {
  word: "Word 文档",
  excel: "表格",
  ppt: "演示文稿",
  pdf: "PDF",
  image: "图片",
  markdown: "Markdown",
  text: "文本",
  audio: "音频",
  video: "视频",
  archive: "压缩包",
  other: "文件",
};

export function fileExt(name: string): string {
  const idx = name.lastIndexOf(".");
  return idx > 0 ? name.slice(idx + 1).toLowerCase() : "";
}

/** 扩展名 → 类别；未知扩展名归 other（仍显示在目录中，不隐藏）。 */
export function kindOf(name: string): FileKind {
  return EXT_MAP[fileExt(name)] ?? "other";
}

/** 字节数 → 人类可读大小。 */
export function formatSize(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  if (bytes < 1024 * 1024 * 1024) return `${(bytes / 1024 / 1024).toFixed(1)} MB`;
  return `${(bytes / 1024 / 1024 / 1024).toFixed(2)} GB`;
}

/** ISO 时间 → 本地短格式（列表修改时间列）。 */
export function formatTime(iso: string): string {
  try {
    const d = new Date(iso);
    if (Number.isNaN(d.getTime())) return iso;
    return d.toLocaleString("zh-CN", { hour12: false });
  } catch {
    return iso;
  }
}
