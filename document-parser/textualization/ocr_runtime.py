"""Local v6 model profiles, hardware-aware CPU selection and ORT fallback."""
from pathlib import Path
import os
import threading
_SETUP_LOCK=threading.Lock()
_CONFIGURED=False
TIERS=('tiny','small','medium')
BACKENDS=('auto','onnxruntime','openvino')
def configure_offline():
 global _CONFIGURED
 from rapidocr.inference_engine.onnxruntime.main import OrtInferSession
 from rapidocr.utils.download_file import DownloadFile
 with _SETUP_LOCK:
  if _CONFIGURED:return
  original=OrtInferSession._init_sess_opts
  def cpu_options(cfg):
   options=original(cfg)
   options.add_session_config_entry('session.set_denormal_as_zero','1')
   if os.environ.get('LAWVERIFY_PARSER_MEMORY_MB') not in (None,'','0'):
    options.enable_cpu_mem_arena=False
   return options
  OrtInferSession._init_sess_opts=staticmethod(cpu_options)
  def no_download(*args,**kwargs):raise RuntimeError('OFFLINE_MODEL_MISSING: runtime downloads are disabled')
  DownloadFile.run=staticmethod(no_download);_CONFIGURED=True

def openvino_cpu():
 from openvino import Core
 core=Core()
 if 'CPU' not in core.available_devices:raise RuntimeError('OpenVINO CPU device unavailable')
 name=core.get_property('CPU','FULL_DEVICE_NAME')
 caps=core.get_property('CPU','OPTIMIZATION_CAPABILITIES')
 if 'FP32' not in caps:raise RuntimeError('OpenVINO CPU FP32 unsupported')
 return str(name)

class OCRRuntime:
 def __init__(self,model_dir,threads,tier,backend):
  if tier not in TIERS:raise ValueError('INVALID_OCR_MODEL')
  if backend not in BACKENDS:raise ValueError('INVALID_OCR_BACKEND')
  if int(threads)<1:raise ValueError('INVALID_OCR_THREADS')
  import cv2
  cv2.setNumThreads(int(threads))
  configure_offline();self.model_dir=Path(model_dir);self.threads=int(threads);self.tier=tier;self.requested=backend;self.fallback_reason=None;self.cpu=None
  self.names=['PP-OCRv6_det_'+tier+'.onnx','PP-OCRv6_rec_'+tier+'.onnx','ch_ppocr_mobile_v2.0_cls_infer.onnx']
  for n in self.names:
   if not (self.model_dir/n).is_file():raise FileNotFoundError('OFFLINE_MODEL_MISSING: '+str(self.model_dir/n))
  chosen='onnxruntime'
  if backend!='onnxruntime':
   try:
    self.cpu=openvino_cpu()
    if backend=='openvino' or 'intel' in self.cpu.lower():chosen='openvino'
    else:self.fallback_reason='Auto selects ORT for CPU not identified as Intel'
   except Exception as exc:self.fallback_reason='OpenVINO device probe: '+str(exc)[:200]
  try:self.engine=self.build(chosen);self.backend=chosen
  except Exception as exc:
   if chosen!='openvino':raise
   self.fallback_reason='OpenVINO initialization: '+str(exc)[:200];self.engine=self.build('onnxruntime');self.backend='onnxruntime'
 def build(self,backend):
  from rapidocr import RapidOCR,OCRVersion,ModelType,EngineType
  p={'Global.text_score':0.0,'Global.max_side_len':3200,'Global.log_level':'error','Det.limit_side_len':960,'Det.limit_type':'min','EngineConfig.onnxruntime.intra_op_num_threads':self.threads,'EngineConfig.onnxruntime.inter_op_num_threads':1,'EngineConfig.openvino.inference_num_threads':self.threads,'EngineConfig.openvino.num_streams':1,'EngineConfig.openvino.performance_hint':'LATENCY','Det.model_path':str(self.model_dir/self.names[0]),'Rec.model_path':str(self.model_dir/self.names[1]),'Cls.model_path':str(self.model_dir/self.names[2]),'Det.ocr_version':OCRVersion.PPOCRV6,'Rec.ocr_version':OCRVersion.PPOCRV6,'Det.model_type':ModelType(self.tier),'Rec.model_type':ModelType(self.tier)}
  for task in ['Det','Rec','Cls']:p[task+'.engine_type']=EngineType(backend)
  engine=RapidOCR(params=p);engine._load_det_model();engine._load_cls_model();engine._load_rec_model();return engine
 def __call__(self,image,use_cls=True):
  try:return self.engine(image,use_cls=use_cls)
  except Exception as exc:
   if self.backend!='openvino':raise
   self.fallback_reason='OpenVINO inference: '+str(exc)[:200];self.engine=None;self.engine=self.build('onnxruntime');self.backend='onnxruntime';return self.engine(image)
 def info(self):return {'model':'PP-OCRv6','tier':self.tier,'requested_backend':self.requested,'backend':self.backend,'cpu':self.cpu,'fallback_reason':self.fallback_reason,'threads':self.threads,'precision':'FP32','runtime_download':False}

def create_ocr(model_dir,threads=2,tier='tiny',backend='auto'):return OCRRuntime(model_dir,threads,tier,backend)
