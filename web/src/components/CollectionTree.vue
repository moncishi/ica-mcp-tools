<template>
  <div v-loading="loading">
    <el-tree
      :data="treeData"
      :props="{ label: 'label', children: 'children' }"
      node-key="id"
      highlight-current
      default-expand-all
      @node-click="onNodeClick"
    >
      <template #default="{ node, data }">
        <span style="display: flex; align-items: center; gap: 6px">
          <el-icon v-if="data.type === 'collection'"><Folder /></el-icon>
          <el-icon v-else><Document /></el-icon>
          <span>{{ node.label }}</span>
          <el-tag v-if="data.type === 'document'" size="small" type="info">
            {{ data.chunkCount }} 片段
          </el-tag>
        </span>
      </template>
    </el-tree>
    <el-empty v-if="!loading && treeData.length === 0" description="暂无知识库" :image-size="60" />
  </div>
</template>

<script setup>
import { ref, onMounted } from 'vue'
import { Folder, Document } from '@element-plus/icons-vue'
import { getCollections, getDocuments } from '../api/kb'

const emit = defineEmits(['select-collection', 'select-document'])

const loading = ref(false)
const treeData = ref([])

async function refresh() {
  loading.value = true
  treeData.value = []

  try {
    const collections = await getCollections()

    for (const coll of collections) {
      const node = {
        id: `coll:${coll.name}`,
        label: `${coll.name} (${coll.count})`,
        type: 'collection',
        collection: coll.name,
        children: [],
      }

      try {
        const docs = await getDocuments(coll.name)
        node.children = docs.map(doc => ({
          id: `doc:${coll.name}:${doc.source}`,
          label: doc.filename,
          type: 'document',
          collection: coll.name,
          source: doc.source,
          chunkCount: doc.chunk_count,
          fileType: doc.file_type,
        }))
      } catch (e) {
        console.warn(`Failed to load docs for ${coll.name}:`, e)
      }

      treeData.value.push(node)
    }
  } catch (e) {
    console.error('Failed to load collections:', e)
  } finally {
    loading.value = false
  }
}

function onNodeClick(data) {
  if (data.type === 'collection') {
    emit('select-collection', data.collection)
  } else if (data.type === 'document') {
    emit('select-document', data.collection, {
      source: data.source,
      filename: data.label,
      chunkCount: data.chunkCount,
      fileType: data.fileType,
    })
  }
}

onMounted(() => {
  refresh()
})

defineExpose({ refresh })
</script>
