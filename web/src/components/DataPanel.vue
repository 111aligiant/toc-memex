<script setup>
/**
 * 数据管理：库在哪、占多大、备份与打开目录。
 *
 * 桌面版没有控制台可打印路径，用户换机时需要在一个屏幕上找到并复制整个
 * 知识库。所有路径都来自服务端 /api/system/library，不由前端拼。
 */
import { onMounted, ref, shallowRef } from 'vue'
import { fetchHealth, fetchLibraryInfo, openLibraryFolder, backupNow } from '@/api'
import { formatBytes, relTime } from '@/utils/format'
import UiButton from '@/components/ui/UiButton.vue'
import UiPanel from '@/components/ui/UiPanel.vue'

const info = shallowRef(null)
const health = shallowRef(null)
const error = shallowRef('')
const busy = shallowRef('')
const notice = shallowRef('')

onMounted(async () => {
  try {
    ;[info.value, health.value] = await Promise.all([fetchLibraryInfo(), fetchHealth()])
  } catch (err) {
    error.value = err.message
  }
})

async function open(which) {
  busy.value = which
  notice.value = ''
  try {
    const result = await openLibraryFolder(which)
    notice.value = `已打开 ${result.opened}`
  } catch (err) {
    error.value = err.message
  } finally {
    busy.value = ''
  }
}

async function copyMcp() {
  const command = health.value?.mcpCommand
  if (!command) return
  try {
    await navigator.clipboard.writeText(command)
    notice.value = `已复制：${command}`
  } catch {
    notice.value = `复制失败，请手动选择：${command}`
  }
}

async function backup() {
  busy.value = 'backup'
  notice.value = ''
  error.value = ''
  try {
    const result = await backupNow()
    notice.value = result.archive ? `已备份到 ${result.archive}` : '还没有数据库可备份'
    info.value = await fetchLibraryInfo()
  } catch (err) {
    error.value = err.message
  } finally {
    busy.value = ''
  }
}
</script>

<template>
  <UiPanel title="数据管理" sub="知识库位置、备份与 MCP 接入">
    <div v-if="error" class="stat-meta dm-error">{{ error }}</div>
    <template v-if="info">
      <div class="dm-row">
        <div>
          <div class="label">知识库目录</div>
          <div class="desc">数据库、OCR 缓存与原文都在这一个目录里；升级或重装程序不会动它。</div>
        </div>
        <code class="path">{{ info.dataDir }}</code>
      </div>
      <div class="dm-row">
        <div>
          <div class="label">占用空间</div>
          <div class="desc">数据库 {{ formatBytes(info.dbBytes) }} · 整个库 {{ formatBytes(info.dataBytes) }}</div>
        </div>
        <UiButton size="sm" :disabled="busy === 'data'" @click="open('data')">打开目录</UiButton>
      </div>
      <div class="dm-row">
        <div>
          <div class="label">备份</div>
          <div class="desc">
            启动时自动保留最近 {{ info.autoBackupKeep }} 份；
            <template v-if="info.backups.length">
              最新：{{ info.backups[0].name }}（{{ formatBytes(info.backups[0].bytes) }}，{{ relTime(info.backups[0].modified) }}）
            </template>
            <template v-else>还没有备份。</template>
          </div>
        </div>
        <UiButton size="sm" :disabled="busy === 'backup'" @click="backup">
          {{ busy === 'backup' ? '备份中…' : '立即备份' }}
        </UiButton>
      </div>
      <div class="dm-row">
        <div>
          <div class="label">MCP 接入</div>
          <div class="desc">把这个命令填进 Claude Code / WorkBuddy / DSH 的 MCP 配置。</div>
        </div>
        <div class="dm-mcp">
          <code class="path">{{ health?.mcpCommand || '—' }}</code>
          <UiButton size="sm" @click="copyMcp">复制</UiButton>
        </div>
      </div>
      <div class="dm-row">
        <div>
          <div class="label">版本</div>
          <div class="desc">{{ health?.packaged ? '桌面版' : '开发版（源码运行）' }}</div>
        </div>
        <span class="value">{{ health?.version || '—' }}</span>
      </div>
    </template>
    <div v-else-if="!error" class="stat-meta">读取中…</div>
    <div v-if="notice" class="dm-notice">{{ notice }}</div>
  </UiPanel>
</template>

<style scoped>
.dm-row {
  display: flex; align-items: center; justify-content: space-between;
  gap: 16px; padding: 11px 0; border-bottom: 1px solid var(--border);
}
.dm-row:last-of-type { border-bottom: 0; }
.dm-row .label { font-size: 12px; }
.dm-row .desc { font-size: 10.5px; color: var(--faint); margin-top: 2px; max-width: 46ch; }
.dm-row .value { font-size: 11.5px; color: var(--muted); font-family: var(--mono); }
.dm-mcp { display: flex; align-items: center; gap: 8px; }
.path {
  font-family: var(--mono); font-size: 10.5px; color: var(--muted);
  background: var(--surface-2); border-radius: 3px; padding: 3px 6px;
  max-width: 34ch; overflow: hidden; text-overflow: ellipsis; white-space: nowrap;
}
.dm-error { color: var(--danger); }
.dm-notice { margin-top: 8px; font-size: 11px; color: var(--ok); word-break: break-all; }
</style>
