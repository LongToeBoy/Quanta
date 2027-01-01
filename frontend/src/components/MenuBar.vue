<script setup lang="ts">
import { nextTick, onMounted, onUnmounted, ref } from 'vue'
import type { ComponentPublicInstance } from 'vue'
import { first, last, step } from '../editor/menu'
import type { Menu, MenuEntry } from '../editor/menu'

const props = defineProps<{ menus: Menu[] }>()
const emit = defineEmits<{ opened: [index: number] }>()
const root = ref<HTMLElement | null>(null)
const open = ref<number | null>(null)
const active = ref(-1)
const sub = ref<number | null>(null)
const subActive = ref(-1)
const focusTop = ref(0)
const tops: HTMLElement[] = []
const els = new Map<string, HTMLElement>()

function setEl(key: string) {
  return (el: Element | ComponentPublicInstance | null) => { if (el) els.set(key, el as HTMLElement); else els.delete(key) }
}
function setTop(i: number) {
  return (el: Element | ComponentPublicInstance | null) => { if (el) tops[i] = el as HTMLElement }
}

const items = () => (open.value === null ? [] : props.menus[open.value].items)
const subItems = () => (sub.value === null ? [] : items()[sub.value]?.items ?? [])

function focusCurrent() {
  void nextTick(() => {
    const key = sub.value !== null && subActive.value >= 0 ? `${open.value}.${sub.value}.${subActive.value}`
      : active.value >= 0 ? `${open.value}.${active.value}` : null
    if (key) els.get(key)?.focus()
    else if (open.value !== null) tops[open.value]?.focus()
  })
}

function openMenu(i: number, focusItem = true) {
  const n = props.menus.length
  i = ((i % n) + n) % n
  if (open.value !== i) emit('opened', i)
  open.value = i
  focusTop.value = i
  sub.value = null
  active.value = focusItem ? first(props.menus[i].items) : -1
  focusCurrent()
}
function openSub(j: number, focusItem = true) {
  active.value = j
  sub.value = j
  subActive.value = focusItem ? first(subItems()) : -1
  focusCurrent()
}
function close(focusBar = false) {
  const i = open.value
  open.value = null
  sub.value = null
  active.value = -1
  if (focusBar && i !== null) tops[i]?.focus()
}
function activate(e: MenuEntry | undefined, j: number, inSub: boolean) {
  if (!e || e.separator || e.disabled) return
  if (e.items && !inSub) { openSub(j); return }
  close()
  ;(document.activeElement as HTMLElement | null)?.blur()
  void e.run?.()
}

function onKey(ev: KeyboardEvent) {
  const k = ev.key
  const handled = () => { ev.preventDefault(); ev.stopPropagation() }
  if (open.value === null) {
    const i = tops.indexOf(ev.target as HTMLElement)
    if (i < 0) return
    if (k === 'ArrowRight' || k === 'ArrowLeft') { handled(); const n = props.menus.length; const t = (i + (k === 'ArrowRight' ? 1 : -1) + n) % n; focusTop.value = t; tops[t]?.focus() }
    else if (k === 'ArrowDown' || k === 'Enter' || k === ' ') { handled(); openMenu(i) }
    else if (k === 'ArrowUp') { handled(); openMenu(i, false); active.value = last(items()); focusCurrent() }
    else if (k === 'Escape') { handled(); tops[i]?.blur() }
    return
  }
  if (k === 'Tab') { close(); return }
  if (sub.value !== null && subActive.value >= 0) {
    const list = subItems()
    if (k === 'ArrowDown' || k === 'ArrowUp') { handled(); subActive.value = step(list, subActive.value, k === 'ArrowDown' ? 1 : -1); focusCurrent() }
    else if (k === 'Home' || k === 'End') { handled(); subActive.value = k === 'Home' ? first(list) : last(list); focusCurrent() }
    else if (k === 'Enter' || k === ' ') { handled(); activate(list[subActive.value], subActive.value, true) }
    else if (k === 'ArrowLeft' || k === 'Escape') { handled(); sub.value = null; focusCurrent() }
    else if (k === 'ArrowRight') { handled(); openMenu(open.value + 1) }
    return
  }
  const list = items()
  if (k === 'ArrowDown' || k === 'ArrowUp') { handled(); sub.value = null; active.value = step(list, active.value, k === 'ArrowDown' ? 1 : -1); focusCurrent() }
  else if (k === 'Home' || k === 'End') { handled(); active.value = k === 'Home' ? first(list) : last(list); focusCurrent() }
  else if (k === 'Enter' || k === ' ') { handled(); if (active.value >= 0) activate(list[active.value], active.value, false) }
  else if (k === 'ArrowRight') { handled(); if (list[active.value]?.items && !list[active.value].disabled) openSub(active.value); else openMenu(open.value + 1) }
  else if (k === 'ArrowLeft') { handled(); openMenu(open.value - 1) }
  else if (k === 'Escape') { handled(); close(true) }
}

function hoverItem(e: MenuEntry, j: number) {
  if (e.separator) return
  active.value = j
  if (e.items && !e.disabled) openSub(j, false)
  else { sub.value = null; els.get(`${open.value}.${j}`)?.focus() }
}

function onOutside(ev: PointerEvent) {
  if (open.value !== null && root.value && !root.value.contains(ev.target as Node)) close()
}
onMounted(() => document.addEventListener('pointerdown', onOutside, true))
onUnmounted(() => document.removeEventListener('pointerdown', onOutside, true))
defineExpose({ close })
</script>

<template>
  <nav ref="root" class="menubar" role="menubar" aria-label="Application menu" @keydown="onKey">
    <div v-for="(m, i) in props.menus" :key="m.label" class="top">
      <button
        :ref="setTop(i)" class="top-btn" :class="{ on: open === i }" role="menuitem" aria-haspopup="menu" :aria-expanded="open === i"
        :tabindex="i === focusTop ? 0 : -1"
        @click="open === i ? close() : openMenu(i, false)" @mouseenter="open !== null && open !== i && openMenu(i, false)"
      >{{ m.label }}</button>
      <div v-if="open === i" class="menu" role="menu" :aria-label="m.label">
        <template v-for="(e, j) in m.items" :key="j">
          <div v-if="e.separator" class="sep" role="separator" />
          <div v-else class="entry">
            <button
              :ref="setEl(`${i}.${j}`)" class="item" :class="{ active: active === j }" tabindex="-1"
              :role="e.checked !== undefined ? 'menuitemcheckbox' : 'menuitem'" :aria-checked="e.checked" :aria-disabled="e.disabled || undefined"
              :aria-haspopup="e.items ? 'menu' : undefined" :aria-expanded="e.items ? sub === j : undefined" :disabled="e.disabled"
              @click="activate(e, j, false)" @mouseenter="hoverItem(e, j)"
            >
              <span class="check">{{ e.checked ? '✓' : '' }}</span>
              <span class="label">{{ e.label }}</span>
              <span class="key">{{ e.shortcut }}</span>
              <span class="arrow">{{ e.items ? '›' : '' }}</span>
            </button>
            <div v-if="e.items && sub === j" class="menu submenu" role="menu" :aria-label="e.label">
              <template v-for="(s, k) in e.items" :key="k">
                <div v-if="s.separator" class="sep" role="separator" />
                <button
                  v-else :ref="setEl(`${i}.${j}.${k}`)" class="item" :class="{ active: subActive === k }" tabindex="-1"
                  :role="s.checked !== undefined ? 'menuitemcheckbox' : 'menuitem'" :aria-checked="s.checked" :disabled="s.disabled"
                  @click="activate(s, k, true)" @mouseenter="subActive = k"
                >
                  <span class="check">{{ s.checked ? '✓' : '' }}</span>
                  <span class="label">{{ s.label }}</span>
                  <span class="key">{{ s.shortcut }}</span>
                  <span class="arrow" />
                </button>
              </template>
            </div>
          </div>
        </template>
      </div>
    </div>
  </nav>
</template>

<style scoped>
.menubar { display: flex; align-items: stretch; }
.top { position: relative; }
.top-btn { border: none; background: transparent; border-radius: 4px; padding: 2px 9px; }
.top-btn:hover, .top-btn.on, .top-btn:focus-visible { background: var(--panel-2); outline: none; }
.menu { position: absolute; top: 100%; left: 0; z-index: 200; min-width: 230px; background: var(--panel); border: 1px solid var(--border);
  border-radius: 6px; padding: 4px; box-shadow: 0 6px 18px #000a; display: flex; flex-direction: column; }
.submenu { top: -5px; left: 100%; }
.entry { position: relative; }
.item { width: 100%; display: flex; align-items: center; gap: 6px; text-align: left; border: none; background: transparent; padding: 4px 8px; border-radius: 4px; white-space: nowrap; }
.item:hover:not(:disabled), .item.active:not(:disabled), .item:focus-visible { background: var(--panel-2); outline: none; }
.check { width: 14px; color: var(--accent); }
.label { flex: 1; }
.key { color: var(--muted); font-size: 12px; margin-left: 18px; }
.arrow { width: 10px; color: var(--muted); }
.sep { height: 1px; background: var(--border); margin: 4px 2px; }
</style>
