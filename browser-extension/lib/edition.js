// 版本开关。打包脚本 scripts/build.mjs 生成免费版时会改写这一行。
// full：完整版，可用 AI 写招呼语（用户自备 API Key）。
// free：免费版，不含 AI，只用本地模板或自定义模板，不申请访问其他网站的权限。
export const EDITION = 'full';

export const FEATURES = {
  ai: EDITION !== 'free',
};

export const EDITION_LABEL = EDITION === 'free' ? '免费版' : '完整版';
