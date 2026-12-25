<script setup lang="ts">
import { computed } from 'vue'
import { qrMatrix } from './qr.ts'

/** کد QR به شکل یک مسیر SVG؛ زمینه همیشه روشن و خانه‌ها تیره‌اند، چون دوربین‌ها کد وارونه را بد می‌خوانند. */
const props = defineProps<{ text: string; label: string }>()

const QUIET = 4
const cells = computed(() => qrMatrix(props.text))
const box = computed(() => `${String(-QUIET)} ${String(-QUIET)} ${side.value} ${side.value}`)
const side = computed(() => String(cells.value.length + 2 * QUIET))
const path = computed(() =>
  cells.value.flatMap((line, y) => line.map((dark, x) => (dark ? `M${String(x)} ${String(y)}h1v1h-1z` : ''))).join(''),
)
</script>

<template>
  <svg
    :viewBox="box"
    role="img"
    :aria-label="label"
    class="qr size-52 self-center rounded-xl"
    shape-rendering="crispEdges"
  >
    <path :d="path" />
  </svg>
</template>

<style scoped>
.qr {
  background: white;
  fill: black;
}
</style>
