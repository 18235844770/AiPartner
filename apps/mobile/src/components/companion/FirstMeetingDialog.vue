<script setup lang="ts">
import { onMounted, ref, watch } from "vue";

import { useKeyboardInset } from "@/composables/useKeyboardInset";
import { errorText } from "@/services/http";
import { useWorkspaceStore } from "@/stores/workspace";
import { namedPersonalityChoices } from "@/domain/persona-view";
import { midnightAssets } from "@/themes/midnight";

const emit = defineEmits<{ finish: [] }>();
const workspace = useWorkspaceStore();
useKeyboardInset();

const namedChoices = namedPersonalityChoices;
const mbtiChoices = [
  { id: "ENFP", label: "ENFP", hint: "热情 · 活泼" },
  { id: "INFP", label: "INFP", hint: "温柔 · 理想" },
  { id: "ENFJ", label: "ENFJ", hint: "主动 · 细腻" },
] as const;
const options = [{ id: "随机", label: "随机", hint: "未知的惊喜" }, ...namedChoices, ...mbtiChoices] as const;
const names = ["谦", "泷", "徐", "月见", "星野", "晚灯", "墨团", "弦月", "小夜"];

const dialog = ref<HTMLDialogElement>();
const name = ref("");
const personality = ref<(typeof options)[number]["id"]>("随机");
const randomPersonality = mbtiChoices[Math.floor(Math.random() * mbtiChoices.length)].id;
const description = ref("");
const nameError = ref(false);
const error = ref("");
const saving = ref(false);

watch(personality, (value) => {
  const picked = namedChoices.find((item) => item.id === value);
  if (picked && !name.value.trim()) {
    name.value = picked.label;
    nameError.value = false;
  }
});

onMounted(() => dialog.value?.showModal());

function suggestName(): void {
  const candidates = names.filter((candidate) => candidate !== name.value.trim());
  name.value = candidates[Math.floor(Math.random() * candidates.length)];
  nameError.value = false;
}

async function save(): Promise<void> {
  if (saving.value) return;
  const trimmedName = name.value.trim();
  nameError.value = !trimmedName;
  if (!trimmedName) {
    dialog.value?.querySelector("input")?.focus();
    return;
  }

  saving.value = true;
  error.value = "";
  try {
    const nextDescription = description.value.trim();
    const named = namedChoices.find((item) => item.id === personality.value);
    await workspace.saveCompanion({
      name: trimmedName,
      ...(named
        ? { persona_key: named.id }
        : { mbti_type: personality.value === "随机" ? randomPersonality : personality.value }),
      ...(nextDescription ? { description: nextDescription } : {}),
    });
    emit("finish");
  } catch (caught) {
    error.value = errorText(caught);
  } finally {
    saving.value = false;
  }
}
</script>

<template>
  <dialog ref="dialog" class="first-meeting" aria-labelledby="first-meeting-title" @cancel.prevent>
    <header class="intro" tabindex="-1" autofocus>
      <div class="ornament" aria-hidden="true">
        <img :src="midnightAssets.decorations.crescent" alt="" />
      </div>
      <div class="portrait">
        <img class="star left" :src="midnightAssets.decorations.star" alt="" />
        <img class="cat" :src="midnightAssets.avatars.default" alt="" />
        <img class="star right" :src="midnightAssets.decorations.star" alt="" />
      </div>
      <h1 id="first-meeting-title">初次相遇</h1>
      <p>为你的 AI 伴侣留下第一份设定</p>
    </header>

    <form novalidate :aria-busy="saving" @submit.prevent="save">
      <div class="field">
        <label for="first-meeting-name">伴侣姓名 <span class="required" aria-hidden="true">*</span></label>
        <div class="name-control">
          <input
            id="first-meeting-name"
            v-model="name"
            required
            maxlength="64"
            autocomplete="off"
            placeholder="给它取一个名字"
            :disabled="saving"
            :aria-invalid="nameError"
            :aria-describedby="nameError ? 'first-meeting-name-error' : undefined"
            @input="nameError = false"
          />
          <button type="button" aria-label="随机取名" :disabled="saving" @click="suggestName">
            <span aria-hidden="true">⚄</span>
          </button>
        </div>
        <p v-if="nameError" id="first-meeting-name-error" class="error" role="alert">请输入伴侣姓名</p>
      </div>

      <fieldset :disabled="saving" aria-describedby="personality-hint">
        <legend>初始性格</legend>
        <div class="choices">
          <label v-for="option in options" :key="option.id" class="choice">
            <input v-model="personality" type="radio" name="first-meeting-personality" :value="option.id" />
            <span class="choice-copy">
              <strong>{{ option.label }}</strong>
              <span>{{ option.hint }}</span>
            </span>
            <span class="mark" aria-hidden="true"></span>
          </label>
        </div>
        <p id="personality-hint" class="personality-hint">性格会在相处中逐渐变化</p>
      </fieldset>

      <div class="field">
        <label for="first-meeting-description">备注（选填）</label>
        <div class="notes">
          <textarea
            id="first-meeting-description"
            v-model="description"
            maxlength="200"
            rows="2"
            placeholder="想让它了解的称呼、相处偏好…"
            :disabled="saving"
          />
          <span class="count">{{ description.length }}/200</span>
        </div>
      </div>

      <p v-if="error" class="error" role="alert">{{ error }}</p>
      <button class="start" type="submit" :disabled="saving">{{ saving ? "正在保存…" : "开始相伴" }}</button>
      <button class="later" type="button" :disabled="saving" @click="emit('finish')">稍后设置</button>
    </form>
  </dialog>
</template>

<style scoped>
.first-meeting {
  --ink: #fff1dc;
  --muted: #d3b7ac;
  --accent: #f55384;
  --line: #75404a;
  position: fixed;
  inset: 0 0 var(--keyboard-inset, 0px);
  margin: auto;
  width: min(85%, 420px, calc(var(--page-width) - 40px));
  max-height: calc(100dvh - var(--keyboard-inset, 0px) - env(safe-area-inset-top) - env(safe-area-inset-bottom) - 24px);
  overflow: auto;
  overscroll-behavior: contain;
  padding: clamp(14px, 4vw, 22px) clamp(14px, 5vw, 28px) 10px;
  border: 1px solid #9d2045;
  border-radius: 24px;
  background: radial-gradient(ellipse at 50% 0%, #36131e, transparent 60%), #190b11;
  box-shadow: 0 18px 60px #0009, inset 0 0 30px #5d203125;
  color: var(--ink);
  color-scheme: dark;
  font-family: "Noto Serif SC", "Songti SC", SimSun, Georgia, serif;
}

.first-meeting::backdrop { background: rgb(10 3 6 / 68%); }
.first-meeting :focus-visible { outline: 2px solid var(--accent); outline-offset: 2px; }
.intro { text-align: center; }
.first-meeting .intro:focus { outline: none; }
.intro p { color: var(--muted); font-size: 14px; }

.ornament,
.intro h1,
.personality-hint {
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 12px;
}

.ornament::before, .ornament::after,
.intro h1::before, .intro h1::after,
.personality-hint::before, .personality-hint::after {
  content: "";
  width: clamp(15px, 9vw, 44px);
  height: 1px;
  background: linear-gradient(90deg, transparent, currentColor);
}

.ornament::after, .intro h1::after, .personality-hint::after { transform: scaleX(-1); }
.ornament img { width: 22px; height: 22px; object-fit: contain; }
.portrait { display: flex; align-items: center; justify-content: center; gap: 20px; margin: 5px 0 3px; }
.cat {
  width: clamp(70px, 11dvh, 106px);
  aspect-ratio: 1;
  object-fit: cover;
  border: 1px solid #e98172;
  border-radius: 50%;
  background: #2b0f19;
  box-shadow: 0 0 20px #c0344745;
}
.star { width: 20px; }
.star.left { transform: translateY(-5px); }
.star.right { transform: translateY(8px) scale(.75); }
.intro h1 { font-size: clamp(24px, 6vw, 33px); line-height: 1.25; letter-spacing: .08em; }
form { display: grid; gap: 13px; margin-top: 16px; }
.field { display: grid; gap: 6px; min-width: 0; }
.field > label, legend { font-size: 16px; font-weight: 700; }
.required, .error { color: #ff83a5; }
.error { font-size: 14px; }

.name-control, .notes, .choice {
  border: 1px solid var(--line);
  border-radius: 9px;
  background: #fff1dc08;
}
.name-control { display: flex; align-items: stretch; }
.name-control input, textarea {
  width: 100%;
  min-width: 0;
  border: 0;
  border-radius: inherit;
  padding: 9px 12px;
  background: transparent;
  color: inherit;
  font: inherit;
  font-size: 16px;
}
.name-control input::placeholder, textarea::placeholder { color: #c4a9a1; }
.name-control button { flex: 0 0 44px; min-height: 44px; font: 25px/1 system-ui, sans-serif; }
fieldset { min-width: 0; margin: 0; padding: 0; border: 0; }
legend { margin-bottom: 6px; padding: 0; }
.choices { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 8px; }
.choice {
  position: relative;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 5px;
  min-height: 49px;
  padding: 5px clamp(6px, 2.5vw, 12px);
  cursor: pointer;
}
.choice input { position: absolute; inset: 0; width: 100%; height: 100%; margin: 0; opacity: 0; cursor: inherit; }
.choice:has(:checked) { border-color: var(--accent); background: linear-gradient(125deg, #572034, #2b111b); }
.choice:has(:focus-visible) { outline: 2px solid var(--accent); outline-offset: 2px; }
.choice-copy { display: grid; line-height: 1.25; }
.choice-copy strong { font-size: 17px; }
.choice-copy > span { color: var(--muted); font-size: 12px; margin-top: 2px; }
.mark { flex: 0 0 15px; height: 15px; border: 1px solid #d38790; border-radius: 50%; }
.choice:has(:checked) .mark { display: grid; place-items: center; background: #df3268; border-color: #df3268; }
.choice:has(:checked) .mark::after {
  content: "";
  width: 8px;
  height: 4px;
  border: solid white;
  border-width: 0 0 2px 2px;
  transform: translateY(-1px) rotate(-45deg);
}
.personality-hint { margin-top: 7px; color: var(--muted); font-size: 12px; }
.notes { display: grid; }
textarea { resize: vertical; min-height: 54px; padding-block: 7px; line-height: 1.35; }
.count { justify-self: end; margin: 0 10px 5px; color: var(--muted); font-size: 12px; }
.start {
  min-height: 46px;
  border: 1px solid #b32b50;
  border-radius: 999px;
  background: radial-gradient(ellipse at 50% 0%, #c81d50, #610e27 77%);
  box-shadow: inset 0 1px 2px #ff829875;
  color: var(--ink);
  font-size: 19px;
  font-weight: 700;
  letter-spacing: .07em;
}
.start:disabled { opacity: .7; }
.later { justify-self: center; min-height: 34px; padding: 0 16px; margin-top: -9px; color: var(--muted); font-size: 13px; }
</style>
