import axios from 'axios'
export const api = axios.create({ baseURL: '/api' })
api.interceptors.request.use(config => {
  const token = localStorage.getItem('token')
  if (token) config.headers.Authorization = `Bearer ${token}`
  return config
})
api.interceptors.response.use(response => response, error => {
  if(error.response?.status===401&&localStorage.getItem('token')){
    localStorage.removeItem('token');localStorage.removeItem('user')
    window.dispatchEvent(new Event('session-expired'))
  }
  return Promise.reject(error)
})
export function errorText(error: unknown): string {
  if (axios.isAxiosError(error)) {
    if (error.response?.data?.detail) return String(error.response.data.detail)
    if (error.response?.status === 500) return '服务器处理失败，请查看后端终端日志'
    if (!error.response) return '无法连接后端服务，请检查后端是否正在运行'
    return error.message
  }
  return String(error)
}
