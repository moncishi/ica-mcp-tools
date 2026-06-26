<template>
  <div>
    <el-form :inline="true" @submit.prevent>
      <el-form-item label="知识库">
        <el-select v-model="collection" filterable allow-create placeholder="选择或新建">
          <el-option v-for="c in collections" :key="c" :label="c" :value="c" />
          <el-option label="auto (使用文件名)" value="auto" />
        </el-select>
      </el-form-item>
      <el-form-item>
        <el-upload
          ref="uploadRef"
          :auto-upload="false"
          :limit="1"
          :on-change="onFileChange"
          accept=".md,.txt,.pdf,.docx,.doc"
        >
          <el-button type="primary" :icon="UploadFilled">选择文件</el-button>
        </el-upload>
      </el-form-item>
      <el-form-item>
        <el-button
          type="success"
          :loading="uploading"
          :disabled="!selectedFile"
          @click="handleUpload"
        >
          上传并入库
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
import { UploadFilled } from '@element-plus/icons-vue'
import { uploadFile } from '../api/kb'

defineProps({
  collections: { type: Array, default: () => [] },
})

const emit = defineEmits(['uploaded'])

const collection = ref('auto')
const selectedFile = ref(null)
const uploading = ref(false)
const result = ref(null)

function onFileChange(file) {
  selectedFile.value = file.raw
}

async function handleUpload() {
  if (!selectedFile.value) return
  uploading.value = true
  result.value = null
  try {
    const data = await uploadFile(selectedFile.value, collection.value)
    result.value = data
    if (data.ok) {
      selectedFile.value = null
      emit('uploaded')
    }
  } catch (e) {
    result.value = { ok: false, error: e.message }
  } finally {
    uploading.value = false
  }
}
</script>
