<script setup>
const t = (key) => key
</script>

<template>
  <h1>{{ t('good') }}</h1>
  <p>{{ t('other.title') }}{{ t('other.missing') }}</p>
</template>
