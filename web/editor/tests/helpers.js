import { createRequire } from 'node:module';
const require = createRequire(import.meta.url);
// The vendored file is a classic script that exports itself under CommonJS.
export const qrcode = require('../vendor/qrcode.js');
