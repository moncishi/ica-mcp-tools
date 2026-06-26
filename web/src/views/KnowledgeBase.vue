<template>
  <el-row :gutter="20">
    <!-- Left: Tree navigation -->
    <el-col :span="8">
      <el-card shadow="hover">
        <template #header>
          <div style="display: flex; justify-content: space-between; align-items: center">
            <span>知识库列表</span>
            <el-button size="small" :icon="Refresh" @click="refreshTree" />
          </div>
        </template>
        <CollectionTree
          ref="treeRef"
          @select-collection="onSelectCollection"
          @select-document="onSelectDocument"
        />
      </el-card>
    </el-col>

    <!-- Right: Content area -->
    <el-col :span="16">
      <!-- Tabs for add operations -->
      <el-card shadow="hover" style="margin-bottom: 20px">
        <el-tabs v-model="activeTab">
          <el-tab-pane label="📁 上传文件" name="file">
            <FileUpload :collections="collectionNames" @uploaded="onDataChange" />
          </el-tab-pane>
          <el-tab-pane label="📝 文本片段" name="snippet">
            <SnippetInput :collections="collectionNames" @submitted="onDataChange" />
          </el-tab-pane>
        </el-tabs>
      </el-card>

      <!-- Document detail -->
      <DocumentDetail
        v-if="selectedDoc"
        :collection="selectedCollection"
        :document="selectedDoc"
        @deleted="onDataChange"
        @chunk-updated="onDataChange"
      />
      <el-card v-else shadow="hover">
        <el-empty description="选择左侧文档查看详情" />
      </el-card>
    </el-col>
  </el-row>
</template>

<script setup>
import { ref, onMounted } from 'vue'
import { Refresh } from '@element-plus/icons-vue'
import CollectionTree from '../components/CollectionTree.vue'
import DocumentDetail from '../components/DocumentDetail.vue'
import FileUpload from '../components/FileUpload.vue'
import SnippetInput from '../components/SnippetInput.vue'
import { getCollections } from '../api/kb'

const treeRef = ref(null)
const selectedCollection = ref('')
const selectedDoc = ref(null)
const activeTab = ref('file')
const collectionNames = ref([])

async function loadCollections() {
  try {
    const cols = await getCollections()
    collectionNames.value = cols.map(c => c.name)
  } catch (e) {
    console.error('Failed to load collections:', e)
  }
}

function refreshTree() {
  treeRef.value?.refresh()
  loadCollections()
}

function onSelectCollection(name) {
  selectedCollection.value = name
  selectedDoc.value = null
}

function onSelectDocument(collection, doc) {
  selectedCollection.value = collection
  selectedDoc.value = doc
}

function onDataChange() {
  refreshTree()
}

onMounted(() => {
  loadCollections()
})
</script>
