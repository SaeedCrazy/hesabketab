<script setup lang="ts">
import { useI18n } from 'vue-i18n'
import SectionTabs from '../../components/SectionTabs.vue'

const PAGES = ['profile', 'profile-security', 'profile-sessions', 'profile-notifications'] as const
const { t } = useI18n()
</script>

<template>
  <SectionTabs :label="t('profile.tabs')" :names="PAGES" />
</template>
