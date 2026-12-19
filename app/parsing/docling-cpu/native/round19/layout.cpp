// SPDX-License-Identifier: MIT
#include <immintrin.h>
#include <omp.h>
#include <cstdint>
extern "C" __declspec(dllexport) int apply_affine(float* x, const float* scale, const float* shift, int channels, int area, int relu) {
    if(!x || !scale || !shift || channels<8 || channels>2048 || channels%8 ||
        area<1 || area>102400 || int64_t(area)*channels>10000000)return -1;
    if(omp_get_max_threads()!=4 || omp_in_parallel())return -2;
    // 沿用 PyTorch 加载的 Intel OpenMP 运行时。拒绝其他线程配置。
    const int pieces=(area+4095)/4096;
    const int jobs=channels*pieces;
#pragma omp parallel for schedule(static)
    for(int job=0;job<jobs;job++){
        int k=(job/pieces);
        int start=(job%pieces)*4096;
        int end=start+4096<area?start+4096:area;
        auto a=_mm256_set1_ps(scale[k]);
        auto b=_mm256_set1_ps(shift[k]);
        float* src=x+area*k;
        int i=start;
        for(;i+8<=end;i+=8){
            // 乘法和加法分开舍入，编译时使用 /fp:precise。
            auto value=_mm256_add_ps(_mm256_mul_ps(_mm256_loadu_ps(src+i),a),b);
            if(relu)value=_mm256_max_ps(_mm256_setzero_ps(),value);
            _mm256_storeu_ps(src+i,value);
        }
        for(;i<end;i++){
            float v=src[i]*scale[k]+shift[k];
            src[i]=(relu && v<0)?0.f:v;
        }
    }
    return 0;
}
