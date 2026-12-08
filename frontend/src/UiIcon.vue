<script setup lang="ts">
defineProps<{name:string}>()
const paths:Record<string,string>={
  dashboard:'M3 3h7v7H3z M14 3h7v7h-7z M3 14h7v7H3z M14 14h7v7h-7z',
  upload:'M12 16V4m-5 5 5-5 5 5M4 16v4h16v-4',
  chat:'M21 11a8 8 0 0 1-8 8H7l-4 3v-6a8 8 0 1 1 18-5ZM8 10h8M8 14h5',
  admin:'M4 6h16M4 12h16M4 18h16M8 3v6M16 9v6M9 15v6',
  evaluation:'M5 3h11l3 3v15H5zM9 11l2 2 4-4M9 17h6',
  monitor:'M3 4h18v13H3zM8 21h8M12 17v4M5 11h4l2-4 3 7 2-3h3',
  security:'M12 3 4 6v6c0 5 8 9 8 9s8-4 8-9V6zM9 12l2 2 4-4',
  document:'M6 3h8l4 4v14H6zM14 3v5h4M9 12h6M9 16h6',
  arrow:'M5 12h14m-5-5 5 5-5 5',
  plus:'M12 5v14M5 12h14',
  search:'M10 3a7 7 0 1 0 0 14 7 7 0 0 0 0-14Zm5 12 6 6',
  refresh:'M20 7v5h-5M4 17v-5h5M6 6a8 8 0 0 1 13 1M18 18a8 8 0 0 1-13-1',
  check:'M5 12l4 4L19 6',
  clock:'M12 3a9 9 0 1 0 0 18 9 9 0 0 0 0-18Zm0 4v5l3 2',
  logout:'M9 4H4v16h5M14 8l4 4-4 4M8 12h12',
  chevron:'m9 5 7 7-7 7',
  alert:'m12 3 10 18H2zM12 9v5m0 3v1'
}
</script>
<template><svg class="ui-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.65" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path :d="paths[name]||paths.document"/></svg></template>
