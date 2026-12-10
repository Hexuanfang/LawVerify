"""Quarter-turn geometry and local-only document orientation inference."""
import math
import numpy as np
from PIL import Image
ANGLES=(0,90,180,270)
def rotate_image(image,clockwise):
 return image.transpose({90:Image.Transpose.ROTATE_270,180:Image.Transpose.ROTATE_180,270:Image.Transpose.ROTATE_90}[clockwise]) if clockwise else image.copy()
def rotate_point(x,y,clockwise):
 return {0:(x,y),90:(1-y,x),180:(1-x,1-y),270:(y,1-x)}[clockwise]
def rotate_box(box,clockwise):
 x0,y0,x1,y1=box;pts=[rotate_point(x,y,clockwise) for x,y in [(x0,y0),(x1,y0),(x1,y1),(x0,y1)]]
 return [min(x for x,y in pts),min(y for x,y in pts),max(x for x,y in pts),max(y for x,y in pts)]
def pdf_converter(page):
 from pypdfium2 import PdfPosConv
 w,h=page.get_size();scale=1000
 return PdfPosConv(page,(0,0,round(w*scale),round(h*scale),0)),round(w*scale),round(h*scale)
def pdf_box(box,converter):
 conv,w,h=converter;x0,y0,x1,y1=box;pts=[conv.to_bitmap(x,y) for x,y in [(x0,y0),(x1,y0),(x1,y1),(x0,y1)]]
 return [min(x for x,y in pts)/w,min(y for x,y in pts)/h,max(x for x,y in pts)/w,max(y for x,y in pts)/h]
def native_direction(tp,converter):
 import pypdfium2 as p
 conv,w,h=converter;votes=[0]*4
 for j in range(tp.count_chars()):
  c=tp.get_text_range(j,1)
  if not c.strip() or not c.isalnum():continue
  a=float(p.raw.FPDFText_GetCharAngle(tp,j));x0,y0,x1,y1=tp.get_charbox(j)
  x,y=conv.to_bitmap(x0,y0);xx,yy=conv.to_bitmap(x0+math.cos(a)*10,y0+math.sin(a)*10)
  angle=math.degrees(math.atan2(yy-y,xx-x))%360;k=round(angle/90)%4
  if abs((angle-90*k+180)%360-180)<10:votes[k]+=1
 total=sum(votes);k=int(np.argmax(votes));reliable=total>=8 and votes[k]/total>=.85
 return {'method':'native_character_angle','correction_clockwise':(-90*k)%360 if reliable else 0,'confidence':votes[k]/total if total else None,'reliable':reliable,'votes':votes}
class DirectionRuntime:
 def __init__(self,path,threads,backend):
  self.path=str(path);self.threads=int(threads);self.fallback_reason=None
  try:self.build(backend)
  except Exception as exc:
   if backend!='openvino':raise
   self.fallback_reason=str(exc)[:180];self.build('onnxruntime')
 def build(self,backend):
  if backend=='openvino':
   from openvino import Core
   self.session=Core().compile_model(self.path,'CPU',{'INFERENCE_NUM_THREADS':self.threads,'NUM_STREAMS':1,'PERFORMANCE_HINT':'LATENCY','INFERENCE_PRECISION_HINT':'f32'})
   self.run=lambda x:next(iter(self.session([x]).values()))
  else:
   import onnxruntime as ort
   opts=ort.SessionOptions();opts.intra_op_num_threads=self.threads;opts.inter_op_num_threads=1;opts.log_severity_level=3;opts.enable_cpu_mem_arena=False;opts.add_session_config_entry('session.set_denormal_as_zero','1')
   self.session=ort.InferenceSession(self.path,sess_options=opts,providers=['CPUExecutionProvider'])
   self.run=lambda x:self.session.run(None,{self.session.get_inputs()[0].name:x})[0]
  self.backend=backend
 def predict(self,image):
  w,h=image.size;scale=256/min(w,h)
  rw,rh=int(w*scale),int(h*scale);left,top=(rw-224)//2,(rh-224)//2
  # 映射回源图中心区域，只生成分类器需要的采样，避免放大长图。
  crop=(left*w/rw,top*h/rh,(left+224)*w/rw,(top+224)*h/rh)
  thumb=image.resize((224,224),Image.Resampling.BILINEAR,box=crop).convert('RGB')
  a=np.asarray(thumb)
  x=((a.astype('float32')/255-np.array([.485,.456,.406],dtype='float32'))/np.array([.229,.224,.225],dtype='float32')).transpose(2,0,1)[None].copy()
  try:scores=np.asarray(self.run(x)).reshape(-1)
  except Exception as exc:
   if self.backend!='openvino':raise
   self.fallback_reason=str(exc)[:180];self.build('onnxruntime');scores=np.asarray(self.run(x)).reshape(-1)
  if scores.size!=4 or not np.isfinite(scores).all():raise ValueError('INVALID_ORIENTATION_OUTPUT')
  if (scores<0).any() or abs(float(scores.sum())-1)>.01:
   scores=np.exp(scores-scores.max());scores/=scores.sum()
  order=np.argsort(scores)[::-1]
  return {'model':'PP-LCNet_x1_0_doc_ori','backend':self.backend,'fallback_reason':self.fallback_reason,'scores':[float(s) for s in scores],'predicted_angle':ANGLES[int(order[0])],'correction_clockwise':(-ANGLES[int(order[0])])%360,'confidence':float(scores[order[0]]),'margin':float(scores[order[0]]-scores[order[1]])}
