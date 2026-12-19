"""利用原件空间约束核验整页云布局提供的阅读顺序。"""
from .hybrid_regions import Block, coverage, normalized, intersection
from .hybrid_text import text_similarity


def _horizontal_overlap(a,b):
    return max(0.,min(a[2],b[2])-max(a[0],b[0]))/min(a[2]-a[0],b[2]-b[0])


def _violations(blocks: list[Block]) -> tuple[int,int]:
    vertical=0
    columns=0
    position={block.ref:i for i,block in enumerate(blocks)}
    left=[b for b in blocks if b.bbox[2]<=.53 and b.bbox[2]-b.bbox[0]>=.15]
    right=[b for b in blocks if b.bbox[0]>=.47 and b.bbox[2]-b.bbox[0]>=.15]
    wide=[b for b in blocks if b.bbox[2]-b.bbox[0]>=.65 and b.bbox[1]<b.bbox[3]]
    for i,a in enumerate(blocks):
        for b in blocks[i+1:]:
            if _horizontal_overlap(a.bbox,b.bbox)>=.45 and b.bbox[3]+.005<a.bbox[1]:
                vertical+=1
    if len(left)>=3 and len(right)>=3:
        for a in left:
            for b in right:
                # 横跨两个版栏的标题或分隔块意味着新的阅读区段。
                lo,hi=sorted(((a.bbox[1]+a.bbox[3])/2,(b.bbox[1]+b.bbox[3])/2))
                if any(lo< (w.bbox[1]+w.bbox[3])/2 <hi for w in wide):continue
                if position[b.ref]<position[a.ref]:columns+=1
    return vertical,columns


def reorder_with_layout(local: list[Block], cloud: list[Block]) -> tuple[list[Block],dict|None]:
    """只在能以全文空间对应证明顺序改善时重排；所有正文和表格仍保留。"""
    if len(local)<3 or len(cloud)<3:return local,None
    mapped={}
    for i,block in enumerate(local):
        direct=[j for j,c in enumerate(cloud) if c.ref==block.ref]
        if len(direct)==1:
            mapped[i]=direct[0];continue
        matches=[]
        for j,candidate in enumerate(cloud):
            if not intersection(block.bbox,candidate.bbox):continue
            overlap=max(coverage(block.bbox,candidate.bbox),coverage(candidate.bbox,block.bbox))
            if overlap<.68:continue
            if block.grid and not candidate.grid:continue
            a,b=normalized(block.text),normalized(candidate.text)
            anchor=bool(a and b and (a in b or b in a))
            if not anchor and text_similarity(block.text,candidate.text)<.65:continue
            matches.append((overlap,j))
        matches.sort(reverse=True)
        if matches and (len(matches)==1 or matches[0][0]-matches[1][0]>=.12):mapped[i]=matches[0][1]
    if len(mapped)<3:return local,None
    mapped_chars=sum(len(normalized(local[i].text)) for i in mapped)
    if mapped_chars<.75*max(1,sum(len(normalized(b.text)) for b in local)):return local,None
    indices=sorted(mapped)
    inversion=sum(mapped[a]>mapped[b] for i,a in enumerate(indices) for b in indices[i+1:])
    if inversion<2:return local,None
    candidate=list(local)
    for target,original in zip(indices,sorted(indices,key=lambda i:(mapped[i],i)),strict=True):candidate[target]=local[original]
    before,after=_violations(local),_violations(candidate)
    if after[0]>before[0] or after[1]>before[1]+1:return local,None
    if sum(before)-sum(after)<2:return local,None
    return candidate,{"mapped_blocks":len(mapped),"mapped_character_ratio":mapped_chars/max(1,sum(len(normalized(b.text)) for b in local)),
                      "previous_violations":before,"resolved_violations":after,"layout_inversions":inversion}
