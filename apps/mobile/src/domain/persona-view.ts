import type { PersonaResponse } from "@/types/api";

export type PersonaView = {
  mbti: string;
  summary: string;
  interests: string[];
};

function record(value: unknown): Record<string, unknown> | null {
  if (typeof value !== "object" || value === null || Array.isArray(value)) {
    return null;
  }
  return value as Record<string, unknown>;
}

function textList(value: unknown): string[] {
  if (!Array.isArray(value)) {
    return [];
  }
  return value.filter((item): item is string => typeof item === "string" && item.trim().length > 0);
}

export const namedPersonalityChoices = [
  { id: "qian", label: "谦", hint: "幽默 · 反差", settingsLabel: "谦 · 幽默反差" },
  { id: "sulong", label: "泷", hint: "温和 · 机灵", settingsLabel: "泷 · 温和机灵" },
  { id: "xu", label: "徐", hint: "乐观 · 自嘲", settingsLabel: "徐 · 乐观自嘲" },
  { id: "caoyang", label: "阳", hint: "慢热 · 温暖", settingsLabel: "阳 · 慢热温暖" },
] as const;

export function namedPersonalityKey(id: string): string | null {
  return namedPersonalityChoices.some((item) => item.id === id) ? id : null;
}

export function readPersonalityChoice(persona: PersonaResponse): string {
  const traits = record(persona.current_version.core_traits);
  const key = traits && typeof traits.persona_key === "string" ? traits.persona_key : "";
  return namedPersonalityKey(key) ?? persona.current_version.mbti_type;
}

export function readPersonaView(persona: PersonaResponse): PersonaView {
  const archive = record(persona.current_version.archive);
  const identity = record(archive?.identity);
  const traits = record(persona.current_version.core_traits);
  const key = traits && typeof traits.persona_key === "string" ? traits.persona_key : "";
  const title = traits && typeof traits.title === "string" ? traits.title : "";
  const summary = identity && typeof identity.identity_summary === "string" ? identity.identity_summary : "";
  return {
    mbti: namedPersonalityKey(key) && title ? title : persona.current_version.mbti_type,
    summary,
    interests: textList(archive?.interests),
  };
}
