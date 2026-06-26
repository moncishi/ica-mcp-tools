<template>
  <el-container style="height: 100vh">
    <el-header style="background: #409eff; display: flex; align-items: center; color: #fff; font-size: 18px; font-weight: bold">
      <span>📚 ica-mcp 知识库管理</span>
    </el-header>
    <el-main style="padding: 20px; background: #f5f5f5">
      <KnowledgeBase />
    </el-main>
  </el-container>
</template>

<script setup>
import KnowledgeBase from './views/KnowledgeBase.vue'
</script>

<style>
* { margin: 0; padding: 0; box-sizing: border-box; }
body { font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif; }
</style>
