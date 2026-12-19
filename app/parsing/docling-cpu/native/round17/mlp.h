// SPDX-License-Identifier: MIT
// NCHWc8 分块。四个相邻像素共享 24 个输出通道的权重。
#pragma once
constexpr size_t Tile=32;
constexpr size_t Rows=12;

template<bool Slice=false>
inline void project(const float* x,size_t stride,const float* weights,const float* bias,
                    const float* residual,float* dst,size_t out_stride,size_t K,size_t M,size_t n,
                    size_t pitch=0,bool finish=true){
    for(size_t m=0;m<M;m+=24) {
        for(size_t u=0;u<n;u+=4){
            for(size_t base=0;base<K;base+=128){
                const size_t end=std::min(K,base+128);
                const auto z=_mm256_setzero_ps();
                __m256 a0=z,a1=z,a2=z,a3=z,b0=z,b1=z,b2=z,b3=z,c0=z,c1=z,c2=z,c3=z;
                for(size_t k=base;k<end;k+=8){
                    auto* row=x+k*stride+u*8;
                    auto* sw=weights+m*(Slice?pitch:K)+k*24;
                    for(size_t i=0;i<8;++i) {
                        const __m256 wa=_mm256_loadu_ps(sw+24*i);
                        const __m256 wb=_mm256_loadu_ps(sw+24*i+8);
                        const __m256 wc=_mm256_loadu_ps(sw+24*i+16);
#define UPDATE(P) {auto t=_mm256_broadcast_ss(row+i+8*P); \
                        a##P=_mm256_fmadd_ps(wa,t,a##P); \
                        b##P=_mm256_fmadd_ps(wb,t,b##P); \
                        c##P=_mm256_fmadd_ps(wc,t,c##P);}
                        UPDATE(0)
                        UPDATE(1)
                        UPDATE(2)
                        UPDATE(3)
#undef UPDATE
                    }
                }
                float* out=dst+m*out_stride+8*u;
                auto* skip=base ? out : (residual?residual+m*out_stride+8*u:nullptr);
                const bool last=end==K && (!Slice || finish);
#define STORE(A,P) {const size_t shift=P*8*out_stride;auto vec=_mm256_loadu_ps(bias+m+8*P); \
                if(skip){A##0=_mm256_add_ps(A##0,_mm256_loadu_ps(skip+shift)); \
                         A##1=_mm256_add_ps(A##1,_mm256_loadu_ps(skip+shift+8)); \
                         A##2=_mm256_add_ps(A##2,_mm256_loadu_ps(skip+shift+16)); \
                         A##3=_mm256_add_ps(A##3,_mm256_loadu_ps(skip+shift+24));} \
                if(last){A##0=_mm256_add_ps(A##0,vec); A##1=_mm256_add_ps(A##1,vec); \
                         A##2=_mm256_add_ps(A##2,vec); A##3=_mm256_add_ps(A##3,vec);} \
                _mm256_storeu_ps(out+shift,A##0);_mm256_storeu_ps(out+shift+8,A##1); \
                _mm256_storeu_ps(out+shift+16,A##2);_mm256_storeu_ps(out+shift+24,A##3);}
                STORE(a,0)
                STORE(b,1)
                STORE(c,2)
#undef STORE
            }
        }
    }
}
size_t mlp_jobs(const Work& j){
    if(j.w%4) return (j.h*j.w+Tile-1)/Tile;
    return ((j.h+Rows-1)/Rows)*((j.w+Tile-1)/Tile);
}
void mlp_tile(const Work& job,size_t start,size_t n){
    const size_t s=job.h*job.w;
    const auto& t=job.input;
    const auto* src=t[0].data+start*8;
    auto* dst=job.dst+start*8;
    const size_t mid=t[1].shape[0];
    alignas(64) float tiles[Tile*144];
    alignas(64) float gate[Tile*192];
    if(job.kind==GatedMlp) {
        for(size_t k=0;k<job.c;k+=8){
            auto gain=_mm256_loadu_ps(t[5].data+k);
            for(size_t x=0;x<n;++x)
                _mm256_store_ps(gate+k*n+8*x,_mm256_mul_ps(gain,_mm256_loadu_ps(src+k*s+8*x)));
        }
    }
    // 每次产生完整的 24 通道组，但必须在原来的第 128 个通道处舍入。
    // 多产生的 8 或 16 个激活值留到下一个分段，不改变 FP32 加法顺序。
    const size_t cin=t[0].shape[1];
    size_t produced=0;
    for(size_t base=0;base<mid;base+=128){
        size_t end=std::min(mid,base+128);
        size_t next=(end+23)/24*24;
        const size_t kept=produced-base;
        const size_t fresh=next-produced;
        if(fresh){
            float* tmp=tiles+kept*n;
            project(job.kind==GatedMlp ? gate : src,job.kind==GatedMlp ? n : s,
                    t[1].data+produced*cin,t[2].data+produced,nullptr,tmp,n,cin,fresh,n);
            activate(tmp,tmp,fresh*n);
        }
        auto* skip=base ? dst : (job.kind==Skip ? src : nullptr);
        project<true>(tiles,n,t[3].data+24*base,t[4].data,skip,dst,s,end-base,job.c,n,mid,end==mid);
        if(next>end) std::memmove(tiles,tiles+(end-base)*n,(next-end)*n*sizeof(float));
        produced=next;
    }
    if(job.kind==GatedMlp) {
        for(size_t k=0;k<job.c;k+=8)
            for(size_t x=0;x<n;++x){
                auto* out=dst+k*s+8*x;
                _mm256_storeu_ps(out,_mm256_add_ps(_mm256_load_ps(gate+k*n+8*x),_mm256_loadu_ps(out)));
            }
    }
}

// 分块内只合并所有通道完全相同的相邻位置。筛选只决定是否继续比较。
__declspec(noinline) bool compact(const Work& j,size_t start,size_t n){
    const size_t s=j.h*j.w;
    const auto* src=j.input[0].data+8*start;
    const size_t cin=j.input[0].shape[1];
    static_assert(Tile<=32);
    uint32_t equal=0;
    for(size_t i=1;i<n;++i){
        if(!std::memcmp(src+i*8,src+(i-1)*8,32)) equal|=1u<<i;
    }
    if(__popcnt(equal)<8)return false;
    for(size_t k=8;k<cin;k+=8){
        auto* p=src+k*s;
        unsigned active=equal;
        while(active){
            unsigned long i;
            _BitScanForward(&i,active);
            active&=active-1;
            if(std::memcmp(p+i*8,p+(i-1)*8,32)) equal&=~(1u<<i);
        }
        if(__popcnt(equal)<8)return false;
    }
    size_t keep[Tile],slot[Tile],m=0;
    for(size_t i=0;i<n;++i){
        if(!(equal&(1u<<i))) keep[m++]=i;
        slot[i]=m-1;
    }
    while(m%4){keep[m]=keep[0];++m;}
    alignas(64) float input[Tile*192],output[Tile*384];
    for(size_t k=0;k<cin;k+=8)
        for(size_t i=0;i<m;++i)
            _mm256_store_ps(input+k*m+i*8,_mm256_loadu_ps(src+k*s+keep[i]*8));
    Work t=j;
    t.input[0].data=input;t.dst=output;t.w=m;t.h=1;
    mlp_tile(t,0,m);
    auto* dst=j.dst+8*start;
    for(size_t k=0;k<j.c;k+=8)
        for(size_t i=0;i<n;++i)
            _mm256_storeu_ps(dst+k*s+i*8,_mm256_load_ps(output+k*m+slot[i]*8));
    return true;
}
void mlp(void* opaque,size_t chunk){
    const auto& j=*static_cast<Work*>(opaque);
    const size_t s=j.h*j.w;
    if(j.w%4){mlp_tile(j,chunk*Tile,std::min(Tile,s-chunk*Tile));return;}
    const size_t nx=(j.w+Tile-1)/Tile;
    const size_t x=(chunk%nx)*Tile,y=(chunk/nx)*Rows;
    const size_t n=std::min(Tile,j.w-x),h=std::min(Rows,j.h-y);
    // 每个操作只依赖同一位置的所有通道。仅在全部通道位模式相同后复制上一行。
    for(size_t r=0;r<h;++r){
        const size_t start=(y+r)*j.w+x;
        bool equal=r!=0;
        for(int64_t k=0;equal && k<j.input[0].shape[1];k+=8){
            const float* src=j.input[0].data+start*8+k*s;
            equal=!std::memcmp(src,src-8*j.w,n*32);
        }
        if(!equal){
            const float* src=j.input[0].data+8*start;
            if(n>=12 && (!std::memcmp(src,src+8,32) ||
                !std::memcmp(src+(n-2)*8,src+(n-1)*8,32)) && compact(j,start,n))continue;
            mlp_tile(j,start,n);continue;
        }
        for(size_t k=0;k<j.c;k+=8){
            auto* out=j.dst+start*8+k*s;
            std::memcpy(out,out-j.w*8,n*32);
        }
    }
}

// 两层步长等于核尺寸的转置卷积。直接写最终位置，保留每次加偏置的顺序。
void head(void* opaque,size_t chunk) {
    const auto& job=*static_cast<Work*>(opaque);
    const size_t w=job.w/4, tiles=(w+Tile-1)/Tile;
    const size_t row=chunk/tiles, start=(chunk%tiles)*Tile;
    const size_t n=std::min(Tile,w-start);
    const auto& t=job.input;
    alignas(64) float buf[Tile*96];
    project(t[0].data+(row*w+start)*8,job.h*w/4,t[1].data,t[2].data,nullptr,buf,n,24,96,n);
    const auto bias=_mm_set1_ps(t[4].data[0]);
    const auto* k=t[3].data;
    const auto zero=_mm_setzero_ps();
    for(size_t x=0;x<n;++x){
        __m128 a=zero,b=zero,c=zero,d=zero;
        for(size_t m=0;m<24;++m){
            const auto z=_mm_max_ps(zero,_mm_load_ps(buf+8*((m/2)*n+x)+4*(m%2)));
            a=_mm_fmadd_ps(z,_mm_set1_ps(k[4*m]),a);
            b=_mm_fmadd_ps(z,_mm_set1_ps(k[4*m+1]),b);
            c=_mm_fmadd_ps(z,_mm_set1_ps(k[4*m+2]),c);
            d=_mm_fmadd_ps(z,_mm_set1_ps(k[4*m+3]),d);
        }
        auto* out=job.dst+row*job.w*4+(start+x)*4;
        _mm_storeu_ps(out,_mm_add_ps(_mm_unpacklo_ps(a,b),bias));
        _mm_storeu_ps(out+job.w,_mm_add_ps(_mm_unpacklo_ps(c,d),bias));
        _mm_storeu_ps(out+2*job.w,_mm_add_ps(_mm_unpackhi_ps(a,b),bias));
        _mm_storeu_ps(out+3*job.w,_mm_add_ps(_mm_unpackhi_ps(c,d),bias));
    }
}
