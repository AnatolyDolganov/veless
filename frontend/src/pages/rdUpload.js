import { ApiError, del, post, request, upload } from '../api.js';

const BASE = '/api/rd';
const MiB = 1024 * 1024;
const MIN_CHUNK = 256 * 1024;
const proxyLimitError = () => new ApiError(413,
  'Сервер не принимает части PDF. Обратитесь к администратору для проверки ограничения размера запроса.', null);

export async function uploadPdf(file, onProgress, api = { del, post, request, upload }, options = {}) {
  const paramsFor = (extra = {}) => ({
    compare: options.compare ?? true,
    ...(options.purpose ? { purpose: options.purpose } : {}),
    ...extra,
  });
  if (file.size <= 50 * MiB) {
    try {
      return await api.upload(`${BASE}/documents`, file, paramsFor());
    } catch (error) {
      // A proxy may have a smaller limit than the direct-upload endpoint.
      if (error.status !== 413) throw error;
    }
  }
  let upload_id;
  try {
    ({ upload_id } = await api.post(`${BASE}/uploads`, { filename: file.name, size: file.size }));
  } catch (error) {
    if (error.status === 413 && /<(?:!doctype|html)\b/i.test(error.detail || '')) throw proxyLimitError();
    throw error;
  }
  const path = `${BASE}/uploads/${upload_id}`;
  try {
    let response = { received: 0 };
    let chunkSize = 8 * MiB;
    while (response.received < file.size) {
      const offset = response.received;
      const body = new FormData();
      body.append('file', file.slice(offset, offset + chunkSize), file.name);
      try {
        response = await api.request(path, { method: 'PUT', params: paramsFor({ offset }), body });
      } catch (error) {
        if (error.status !== 413) throw error;
        if (chunkSize <= MIN_CHUNK) {
          throw proxyLimitError();
        }
        chunkSize = Math.max(MIN_CHUNK, chunkSize / 2);
        continue;
      }
      onProgress(Math.round(100 * response.received / file.size));
    }
    return response;
  } catch (error) {
    await api.del(path).catch(() => {});
    throw error;
  }
}
