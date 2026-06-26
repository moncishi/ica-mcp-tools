import axios from 'axios'

const api = axios.create({
  baseURL: '/api/kb',
  timeout: 120000,
})

// ---- Read operations ----

export async function getCollections() {
  const { data } = await api.get('/collections')
  return data.collections || []
}

export async function getDocuments(collection) {
  const { data } = await api.get(`/collections/${encodeURIComponent(collection)}`)
  return data.documents || []
}

export async function getChunks(collection, source) {
  const { data } = await api.get('/chunks', {
    params: { collection, source },
  })
  return data.chunks || []
}

// ---- Write operations ----

export async function uploadFile(file, collection) {
  const fd = new FormData()
  fd.append('file', file)
  fd.append('collection', collection || 'auto')
  const { data } = await api.post('/ingest/file', fd)
  return data
}

export async function submitSnippet(title, content, collection) {
  const { data } = await api.post('/ingest/snippet', {
    title,
    content,
    collection: collection || 'snippets',
  })
  return data
}

export async function deleteDocument(collection, source) {
  const { data } = await api.delete('/documents', {
    params: { collection, source },
  })
  return data
}

export async function updateChunk(collection, chunkId, newContent) {
  const { data } = await api.put(`/chunks/${encodeURIComponent(chunkId)}`, {
    collection,
    content: newContent,
  })
  return data
}
