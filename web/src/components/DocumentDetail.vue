<template>
  <el-card shadow="hover">
    <template #header>
      <div style="display: flex; justify-content: space-between; align-items: center">
        <div>
          <el-icon><Document /></el-icon>
          <span style="margin-left: 6px; font-weight: bold">{{ document.filename }}</span>
          <el-tag size="small" style="margin-left: 8px">{{ document.chunkCount }} 片段</el-tag>
        </div>
        <el-popconfirm title="确定删除该文档及所有片段？" @confirm="handleDelete">
          <template #reference>
            <el-button type="danger" size="small" :loading="deleting">删除文档</el-button>
          </template>
        </el-popconfirm>
      </div>
    </template>

    <div v-loading="loading">
      <div v-for="chunk in chunks" :key="chunk.id" class="chunk-item">
        <div class="chunk-header">
          <el-tag size="small" type="info">{{ chunk.id }}</el-tag>
          <el-button size="small" type="primary" link @click="openEdit(chunk)">编辑</el-button>
        </div>
        <pre class="chunk-content">{{ chunk.content }}</pre>
      </div>
      <el-empty v-if="!loading && chunks.length === 0" description="无片段" :image-size="60" />
    </div>

    <!-- Edit dialog -->
    <el-dialog v-model="editVisible" title="编辑片段" width="600px">
      <el-input
        v-model="editContent"
        type="textarea"
        :rows="8"
        placeholder="片段内容"
      />
      <template #footer>
        <el-button @click="editVisible = false">取消</el-button>
        <el-button type="primary" :loading="saving" @click="handleSave">保存</el-button>
      </template>
    </el-dialog>
  </el-card>
</template>

<script setup>
import { ref, watch } from 'vue'
import { Document } from '@element-plus/icons-vue'
import { ElMessage } from 'element-plus'
import { getChunks, deleteDocument, updateChunk } from '../api/kb'

const props = defineProps({
  collection: { type: String, required: true },
  document: { type: Object, required: true },
})

const emit = defineEmits(['deleted', 'chunk-updated'])

const loading = ref(false)
const deleting = ref(false)
const saving = ref(false)
const chunks = ref([])
const editVisible = ref(false)
const editContent = ref('')
const editChunkId = ref('')

async function loadChunks() {
  loading.value = true
  try {
    chunks.value = await getChunks(props.collection, props.document.source)
  } catch (e) {
    ElMessage.error('加载片段失败: ' + e.message)
  } finally {
    loading.value = false
  }
}

async function handleDelete() {
  deleting.value = true
  try {
    await deleteDocument(props.collection, props.document.source)
    ElMessage.success('文档已删除')
    emit('deleted')
  } catch (e) {
    ElMessage.error('删除失败: ' + e.message)
  } finally {
    deleting.value = false
  }
}

function openEdit(chunk) {
  editChunkId.value = chunk.id
  editContent.value = chunk.content
  editVisible.value = true
}

async function handleSave() {
  saving.value = true
  try {
    await updateChunk(props.collection, editChunkId.value, editContent.value)
    ElMessage.success('片段已更新')
    editVisible.value = false
    emit('chunk-updated')
    await loadChunks()
  } catch (e) {
    ElMessage.error('更新失败: ' + e.message)
  } finally {
    saving.value = false
  }
}

watch(() => props.document, () => {
  if (props.document) {
    loadChunks()
  }
}, { immediate: true })
</script>

<style scoped>
.chunk-item {
  border: 1px solid #ebeef5;
  border-radius: 6px;
  padding: 12px;
  margin-bottom: 12px;
}
.chunk-header {
  display: flex;
  justify-content: space-between;
  align-items: center;
  margin-bottom: 8px;
}
.chunk-content {
  white-space: pre-wrap;
  word-break: break-word;
  font-size: 13px;
  color: #333;
  background: #fafafa;
  padding: 8px;
  border-radius: 4px;
  max-height: 200px;
  overflow-y: auto;
}
</style>
