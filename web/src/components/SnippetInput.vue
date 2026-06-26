<template>
  <div>
    <el-form @submit.prevent>
      <el-form-item label="标题">
        <el-input v-model="title" placeholder="知识片段标题（可选）" />
      </el-form-item>
      <el-form-item label="内容">
        <el-input
          v-model="content"
          type="textarea"
          :rows="4"
          placeholder="粘贴知识片段内容..."
        />
      </el-form-item>
      <el-form-item label="知识库">
        <el-select v-model="collection" filterable allow-create placeholder="选择或新建">
          <el-option v-for="c in collections" :key="c" :label="c" :value="c" />
        </el-select>
      </el-form-item>
      <el-form-item>
        <el-button
          type="success"
          :loading="submitting"
          :disabled="!content.trim()"
          @click="handleSubmit"
        >
          提交入库
        </el-button>
      </el-form-item>
    </el-form>
    <div v-if="result" style="margin-top: 8px">
      <el-alert
        :type="result.ok ? 'success' : 'error'"
        :title="result.ok ? result.result : result.error"
        show-icon
        closable
        @close="result = null"
      />
    </div>
  </div>
</template>

<script setup>
import { ref } from 'vue'
import { submitSnippet } from '../api/kb'

defineProps({
  collections: { type: Array, default: () => [] },
})

const emit = defineEmits(['submitted'])

const title = ref('')
const content = ref('')
const collection = ref('snippets')
const submitting = ref(false)
const result = ref(null)

async function handleSubmit() {
  if (!content.value.trim()) return
  submitting.value = true
  result.value = null
  try {
    const data = await submitSnippet(title.value, content.value, collection.value)
    result.value = data
    if (data.ok) {
      title.value = ''
      content.value = ''
      emit('submitted')
    }
  } catch (e) {
    result.value = { ok: false, error: e.message }
  } finally {
    submitting.value = false
  }
}
</script>
