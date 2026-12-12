export function alignedRegionLayout(regions, imageHeight, heights, gap) {
  let bottom = -gap;
  const points = regions.map(({ box }, index) => {
    const source = box[1] * imageHeight;
    const text = Math.max(source, bottom + gap);
    bottom = text + heights[index];
    return { source, text };
  });
  return { points, height:Math.max(imageHeight, bottom) };
}

export function mapAlignedOffset(points, offset, from, to) {
  let previous = { source:0, text:0 };
  for (const point of points) {
    if (point[from] === previous[from]) continue;
    if (offset <= point[from]) {
      const fraction = (offset - previous[from]) / (point[from] - previous[from]);
      return previous[to] + fraction * (point[to] - previous[to]);
    }
    previous = point;
  }
  return previous[to] + offset - previous[from];
}
