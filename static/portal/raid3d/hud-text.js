// Canvas HUD 文字排版工具：严禁使用 ctx.fillText 的第 4 参数水平压扁字形。
// 单行超宽一律按实测宽度截断补省略号；多行正文与提示框按实际字宽自动换行。

export function fitText(ctx, text, maxWidth) {
  const s = String(text ?? '');
  if (!s || !(maxWidth > 0) || ctx.measureText(s).width <= maxWidth) return s;
  const ell = '…';
  const ellW = ctx.measureText(ell).width;
  if (ellW >= maxWidth) return ell;
  const chars = Array.from(s);
  let lo = 0;
  let hi = chars.length;
  while (lo < hi) {
    const mid = (lo + hi + 1) >> 1;
    if (ctx.measureText(chars.slice(0, mid).join('')).width + ellW <= maxWidth) lo = mid;
    else hi = mid - 1;
  }
  return lo > 0 ? chars.slice(0, lo).join('').trimEnd() + ell : ell;
}

export function wrapText(ctx, text, maxWidth, maxLines = 4) {
  const raw = String(text ?? '').trim();
  if (!raw) return [];
  if (!(maxWidth > 0)) return [raw];
  const paragraphs = raw.split(/\r?\n/);
  const lines = [];
  const noStart = /^[，。、；：！？）》】」]/;

  for (const para of paragraphs) {
    const trimmed = para.trim();
    if (!trimmed) continue;
    const tokens = trimmed.match(/[0-9A-Za-z]+(?:[.%→/+:-][0-9A-Za-z%]+)*|\s+|./gu) || [];
    let line = '';
    for (let i = 0; i < tokens.length; i++) {
      let tok = tokens[i];
      if (!line && /^\s+$/.test(tok)) continue;
      const next = line + tok;
      if (line && ctx.measureText(next).width > maxWidth) {
        if (noStart.test(tok)) {
          // 标点/右括号绝不孤立出现在行首，也不溢出框宽：把前一个字符顺延到下一行
          const chars = Array.from(line.trimEnd());
          if (chars.length > 1) {
            const carried = chars.pop();
            lines.push(chars.join(''));
            line = carried + tok;
          } else {
            lines.push(line.trimEnd());
            line = tok;
          }
        } else {
          lines.push(line.trimEnd());
          line = tok.trimStart();
          // 单个超长英文/数字词本身超宽时逐字切分，保证任何一行都不溢出
          while (line && ctx.measureText(line).width > maxWidth && lines.length < maxLines) {
            const fitted = fitText(ctx, line, maxWidth).slice(0, -1);
            if (!fitted) break;
            lines.push(fitted);
            line = line.slice(fitted.length);
          }
        }
        if (lines.length >= maxLines) {
          const rest = (line + tokens.slice(i + 1).join('')).trim();
          if (rest) lines[maxLines - 1] = fitText(ctx, lines[maxLines - 1] + rest, maxWidth);
          else lines[maxLines - 1] = fitText(ctx, lines[maxLines - 1], maxWidth);
          return lines;
        }
      } else {
        line = next;
      }
    }
    if (line.trim()) {
      if (lines.length >= maxLines) {
        lines[maxLines - 1] = fitText(ctx, lines[maxLines - 1] + ' ' + line.trim(), maxWidth);
        return lines;
      }
      lines.push(fitText(ctx, line.trim(), maxWidth));
    }
  }
  return lines;
}

export function fillFitText(ctx, text, x, y, maxWidth) {
  ctx.fillText(maxWidth > 0 ? fitText(ctx, text, maxWidth) : String(text ?? ''), x, y);
}
