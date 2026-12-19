// 识别保留每一行和原始宽度。只将同一批样本、当前投影内的相同输入临时合并。
inline bool same8(const float* a,const float* b) {
    const auto v=_mm256_xor_ps(_mm256_loadu_ps(a),_mm256_loadu_ps(b));
    const auto z=_mm256_castps_si256(v);
    return _mm256_testz_si256(z,z)!=0;
}

// 首组八通道用于筛选最长候选区间。全部通道的位模式一致才允许复用。
inline size_t repeated(const Work& j,const float* src,size_t count,size_t& first) {
    constexpr size_t threshold=8;
    if(count<=threshold)return 0;
    size_t best=0;
    for(size_t t=threshold;t<count;t+=threshold){
        if(!same8(src+8*t,src+8*(t-1)))continue;
        size_t l=t-1,r=t;
        while(l && same8(src+8*(l-1),src+8*t))--l;
        while(r+1<count && same8(src+8*(r+1),src+8*t))++r;
        if(r-l>best){best=r-l;first=l;}
        t=r;
    }
    if(best<threshold)return 0;
    for(size_t k=8;k<size_t(j.input[0].shape[1]);k+=8){
        const auto* p=src+k*j.h*j.w+8*first;
        if(std::memcmp(p,p+8,best*32))return 0;
    }
    return best;
}

__declspec(noinline) void reduced(Work tmp,size_t count,size_t pivot,size_t skip) {
    const size_t cin=tmp.input[0].shape[1],area=tmp.h*tmp.w;
    const size_t used=count-skip, n=(used+3)&~size_t(3);
    const size_t before=pivot+1,after=used-before;
    alignas(64) float buffer[Tile*384],out[Tile*384];
    const auto* src=tmp.input[0].data;
    auto* dst=tmp.dst;
    const bool gated=tmp.kind==GatedMlp;
    for(size_t k=0;k<cin;k+=8){
        auto* row=buffer+k*n;
        auto* p=src+k*area;
        std::memcpy(row,p,before*32);
        if(after)std::memcpy(row+before*8,p+(before+skip)*8,after*32);
        if(gated){
            auto g=_mm256_loadu_ps(tmp.input[5].data+k);
            for(size_t i=0;i<used;i++)
                _mm256_store_ps(row+i*8,_mm256_mul_ps(g,_mm256_load_ps(row+i*8)));
        }
        for(size_t i=used;i<n;i++)_mm256_store_ps(row+i*8,_mm256_setzero_ps());
    }
    tmp.input[0].data=buffer;tmp.dst=out;tmp.h=1;tmp.w=n;
    if(gated)tmp.kind=Mlp;
    mlp_tile(tmp,0,n);
    for(size_t k=0;k<tmp.c;k+=8){
        auto* row=out+k*n;
        auto* p=dst+k*area;
        if(gated)for(size_t i=0;i<used;i++)
            _mm256_store_ps(row+i*8,_mm256_add_ps(_mm256_load_ps(buffer+k*n+i*8),_mm256_load_ps(row+i*8)));
        std::memcpy(p,row,before*32);
        auto v=_mm256_load_ps(row+pivot*8);
        for(size_t i=before;i<before+skip;i++)_mm256_storeu_ps(p+i*8,v);
        if(after)std::memcpy(p+(before+skip)*8,row+before*8,after*32);
    }
}
