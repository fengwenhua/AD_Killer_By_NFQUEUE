import { computed, ref } from 'vue';
import { PATHS } from '../services/api.js';
import { lastJson, lines } from '../domain/rules.js';
import { observeApply, validApplyRevision } from '../domain/apply.js';
import { useLifetime } from './useLifetime.js';

// Base64 is carried in a shell argument by the manager bridge.
const IMPORT_BYTES = 64 * 1024;
const MAX_RULE_LINES = 20000;
function combinedRules(black, white) {
  return [...lines(black), ...lines(white).map(rule => rule.startsWith('@@') ? rule : '@@' + rule)];
}

export function useCustomRules(api, feedback) {
  const life = useLifetime();
  const black = ref(''), white = ref(''), ready = ref(false), saving = ref(false);
  const importing = ref(false), importMessage = ref(''), importKind = ref('');
  const blackCount = computed(() => lines(black.value).length), whiteCount = computed(() => lines(white.value).length);
  async function load() {
    ready.value = false;
    try {
      const all = lines(await api.readFile(PATHS.custom));
      black.value = all.filter(s => !s.startsWith('@@')).join('\n');
      white.value = all.filter(s => s.startsWith('@@')).map(s => s.slice(2).trim()).join('\n'); ready.value = true;
    } catch (error) {
      feedback.log('自定义规则未能读取，已禁止保存：' + error.message, 'error');
      feedback.toast('规则读取失败，原文件未修改');
    }
  }
  async function importFile(file) {
    if (!file || !ready.value || saving.value || importing.value) return;
    importMessage.value = '';
    importKind.value = '';
    importing.value = true;
    try {
      if (file.size > IMPORT_BYTES) throw new Error('请选择 64 KiB 以内的 TXT 文件。');
      const bytes = await file.arrayBuffer();
      if (!life.active || !ready.value) return;
      let text;
      try { text = new TextDecoder('utf-8', { fatal: true }).decode(bytes); }
      catch { throw new Error('无法识别文件编码，请另存为 UTF-8 后重试。'); }
      const result = await api.previewRuleImport(text);
      if (!life.active || !ready.value) return;
      const preview = lastJson(result.stdout);
      if (result.code || preview?.status !== 'ok' || typeof preview.content !== 'string' ||
          !Number.isSafeInteger(preview.skipped) || preview.skipped < 0) {
        throw new Error(preview?.message || '无法校验导入内容，请确认模块和界面均已更新。');
      }
      const seen = new Set(combinedRules(black.value, white.value).map(rule => rule.toLowerCase()));
      const addedBlack = [], addedWhite = [];
      let duplicates = 0;
      for (const rule of lines(preview.content)) {
        if (seen.has(rule)) { duplicates++; continue; }
        seen.add(rule);
        if (rule.startsWith('@@')) addedWhite.push(rule.slice(2));
        else addedBlack.push(rule);
      }
      const summary = `跳过 ${preview.skipped} 条不支持的规则、${duplicates} 条重复规则。`;
      if (!addedBlack.length && !addedWhite.length) {
        importMessage.value = '没有可追加的规则。' + summary;
        return;
      }
      const nextBlack = [black.value, ...addedBlack].filter(Boolean).join('\n');
      const nextWhite = [white.value, ...addedWhite].filter(Boolean).join('\n');
      const combined = combinedRules(nextBlack, nextWhite);
      if (combined.length > MAX_RULE_LINES || new TextEncoder().encode(combined.join('\n') + '\n').length > IMPORT_BYTES) {
        throw new Error('合并后的草稿超过 64 KiB 或 20000 行，请缩小导入范围。');
      }
      black.value = nextBlack;
      white.value = nextWhite;
      importKind.value = 'success';
      importMessage.value = `已追加 ${addedBlack.length} 条黑名单、${addedWhite.length} 条白名单。\n` + summary + '检查后点“保存并热重载”。';
    } catch (error) {
      if (life.active) {
        importKind.value = 'error';
        importMessage.value = error.message || '无法读取所选文件。';
      }
    } finally { importing.value = false; }
  }
  async function save() {
    if (!ready.value || saving.value || importing.value) return;
    saving.value = true;
    try {
      await life.wait(32);
      if (!life.active) return;
      const all = combinedRules(black.value, white.value);
      const write = await api.writeFile(PATHS.custom, all.join('\n') + (all.length ? '\n' : ''));
      if (!life.active) return;
      if (write.code) { feedback.log('自定义规则写入失败：' + write.stderr, 'error'); feedback.toast('保存失败'); return; }
      const revision = lastJson(write.stdout)?.revision;
      const result = await api.command('--reload' + (validApplyRevision(revision) ? ' custom ' + revision : ''));
      const outcome = await observeApply(api, result, life);
      if (!life.active) return;
      feedback.log(outcome.message, outcome.level); feedback.toast(outcome.message);
    } catch (error) {
      if (life.active) { feedback.log('保存或应用结果未确认：' + error.message, 'error'); feedback.toast('结果未确认，请重新读取配置并核对'); }
    } finally { saving.value = false; }
  }
  return { black, white, ready, saving, importing, importMessage, importKind, blackCount, whiteCount, load, save, importFile };
}
