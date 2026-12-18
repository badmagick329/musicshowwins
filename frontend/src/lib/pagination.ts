export const archivePageSize = 100;

export const winsPageSize = 20;

export function archivePageCount(resultCount: number, pageSize = archivePageSize) {
  return Math.max(1, Math.ceil(resultCount / pageSize));
}
