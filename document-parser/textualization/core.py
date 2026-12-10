"""Local-only textualization. Unicode offsets are code points, half-open."""
from __future__ import annotations
from contextlib import closing
import hashlib,io,re,time,threading,unicodedata,zipfile,posixpath
from pathlib import Path
from PIL import Image,ImageOps,ImageSequence
from lxml import etree as ET
VERSION='0.4.0'
ROOT=Path(__file__).resolve().parents[1]
NS={'w':'http://schemas.openxmlformats.org/wordprocessingml/2006/main','a':'http://schemas.openxmlformats.org/drawingml/2006/main','r':'http://schemas.openxmlformats.org/officeDocument/2006/relationships','v':'urn:schemas-microsoft-com:vml'}
W='{'+NS['w']+'}'
class Stop(Exception): pass
class Engine:
 def __init__(self,config=None,model_dir=None):
  self.config={'ocr_model':'tiny','ocr_backend':'auto','threads':2,'dpi':240,'max_pixels':60000000,'max_pages':3000,'max_file_bytes':536870912,'max_unpacked_bytes':536870912,'timeout':600,'low_confidence':0.80,**(config or {})}
  self.model_dir=Path(model_dir) if model_dir is not None else ROOT/'models/ocr'
  self.ocr_initialization_seconds=0
  self._direction=None;self._ocr=None;self._lock=threading.Lock();self._cancel=threading.Event()
 def cancel(self): self._cancel.set()
 def check(self):
  if self._cancel.is_set(): raise Stop('CANCELLED')
  if time.perf_counter()>self.deadline:raise Stop('TIMEOUT')
 def warn(self,code,message,**where): self.doc['warnings'].append({'code':code,'message':message,**where})
 def block(self,text,locator,role='paragraph',method='native',engine=None,confidence=None,**extra):
  text=text.replace('\r\n','\n').replace('\r','\n').replace('\x00','')
  if not text.strip():return
  b={'id':f'b{len(self.doc["blocks"])+1:06d}','order':len(self.doc['blocks'])+1,'type':role,'text':text,'raw_text':extra.pop('raw_text',text),'locator':locator,'extraction':{'method':method,'engine':engine or self.fmt,'confidence':confidence},**extra}
  self.doc['blocks'].append(b)
  if self.callback:self.callback({'event':'block','block':b})
  return b
 def page(self,number,**kw):
  p={'page':number,'status':'completed',**kw};self.doc['pages'].append(p);return p
 def get_ocr(self):
  if self._ocr is None:
   from .ocr_runtime import create_ocr
   started=time.perf_counter()
   self._ocr=create_ocr(self.model_dir,self.config['threads'],self.config['ocr_model'],self.config['ocr_backend'])
   self.ocr_initialization_seconds+=time.perf_counter()-started
  return self._ocr
 def ocr(self,img,loc,page=None,native=None,orient=True,region=None):
  self.check()
  import numpy as np
  if img.width*img.height>self.config['max_pixels']:raise ValueError('PIXEL_LIMIT')
  img=ImageOps.exif_transpose(img).convert('RGB');w,h=img.size
  from .orientation import rotate_image,rotate_box
  direction=self.orient_image(img,page) if orient else {'correction_clockwise':0}
  correction=direction['correction_clockwise'];img=rotate_image(img,correction);w,h=img.size
  if page is not None and region is None:
   p=next((p for p in self.doc['pages'] if p['page']==page),None)
   if p is not None:p['orientation']=direction;p['display_rotation']=correction
  runtime=self.get_ocr();t=time.perf_counter(); output=runtime(np.asarray(img)[:,:,::-1].copy()); result=zip(output.boxes if output.boxes is not None else [],output.txts or [],output.scores or []);self.ocr_seconds+=time.perf_counter()-t
  self.doc['processing_info']['ocr']=self._ocr.info()
  if self._ocr.fallback_reason:self.warn('OCR_BACKEND_FALLBACK',self._ocr.fallback_reason,page=page)
  n=0
  for box,text,score in result or []:
   self.check()
   if not text.strip():continue
   xs=[float(p[0])/w for p in box];ys=[float(p[1])/h for p in box];bbox=[max(0,min(xs)),max(0,min(ys)),min(1,max(xs)),min(1,max(ys))]
   bbox=rotate_box(bbox,(-correction)%360)
   if region:
    x0,y0,x1,y1=region;bbox=[x0+bbox[0]*(x1-x0),y0+bbox[1]*(y1-y0),x0+bbox[2]*(x1-x0),y0+bbox[3]*(y1-y0)]
   if native:
    overlaps=[b for b in native if overlap(bbox,b['locator'].get('bbox',[0,0,0,0]))>.35]
    value=normalized_line(text)
    if any(value==normalized_line(b['text']) for b in overlaps):continue
   b=self.block(text,{**loc,'bbox':bbox},'image_text','ocr','rapidocr-ppocrv6-'+self._ocr.tier+'-'+self._ocr.backend,float(score),orientation=direction);n+=1
   if re.search(r'\d',text):self.warn('OCR_NUMERIC_REVIEW','含数字的 OCR 文本需人工核对金额、日期或案号',block_id=b['id'],page=page)
   if score<self.config['low_confidence']:self.warn('OCR_LOW_CONFIDENCE','识别分数偏低，需要人工核对',block_id=b['id'],page=page)
  if not n and not native:self.warn('OCR_NO_TEXT','OCR 未检测到文字，可能为空白或识别失败',page=page)
  return n
 def orient_image(self,img,page):
  from .orientation import DirectionRuntime,rotate_image
  import numpy as np
  self.check();t=time.perf_counter()
  try:
   runtime=self.get_ocr()
   if self._direction is None:
    started=time.perf_counter();self._direction=DirectionRuntime(self.model_dir/'PP-LCNet_x1_0_doc_ori.onnx',self.config['threads'],runtime.backend);self.direction_initialization_seconds+=time.perf_counter()-started
   direction=self._direction.predict(img)
   direction['method']='document_orientation_model';direction['reliable']=direction['confidence']>=.90 and direction['margin']>=.75
   # Blank images should never be rotated because of a classifier prior.
   iw,ih=img.size;ratio=min(1,512/max(iw,ih));small=img.resize((max(1,int(iw*ratio)),max(1,int(ih*ratio))));a=np.asarray(small.convert('L'))
   if float(a.std())<2:
    direction.update(correction_clockwise=0,reliable=False,method='blank_or_low_contrast')
   elif not direction['reliable']:
    started=time.perf_counter();probe=img.copy();probe.thumbnail((1200,1200));candidates=[]
    for angle in (0,90,180,270):
     self.check();im=rotate_image(probe,angle);out=runtime(np.asarray(im.convert('RGB'))[:,:,::-1].copy(),use_cls=False);scores=list(out.scores) if out.scores is not None else []
     texts=list(out.txts) if out.txts is not None else [];boxes=list(out.boxes) if out.boxes is not None else [];valid=[(sum(c.isalnum() for c in text),float(score)) for text,score,box in zip(texts,scores,boxes) if float(score)>=.65 and np.linalg.norm(box[1]-box[0])>=np.linalg.norm(box[2]-box[1])]
     chars=sum(n for n,score in valid);weighted=sum(min(n,80)*score*score for n,score in valid)
     candidates.append({'correction_clockwise':angle,'characters':chars,'score':weighted})
    self.orientation_review_seconds+=time.perf_counter()-started
    ranked=sorted(candidates,key=lambda x:x['score'],reverse=True);best,second=ranked[:2]
    reliable=best['characters']>=12 and best['score']>second['score']*1.15+2
    direction.update(method='ocr_direction_review',reliable=reliable,review=candidates,correction_clockwise=best['correction_clockwise'] if reliable else 0)
   if not direction['reliable']:self.warn('ORIENTATION_UNCERTAIN','文字方向无法可靠确定，保留源方向，请人工核对',page=page)
   if direction.get('fallback_reason'):self.warn('ORIENTATION_BACKEND_FALLBACK',direction['fallback_reason'],page=page)
   return direction
  except (Stop,MemoryError):raise
  except Exception as exc:
   self.warn('ORIENTATION_FAILED','方向判断失败，保留源方向：'+str(exc)[:180],page=page)
   return {'method':'failed','correction_clockwise':0,'reliable':False}
  finally:self.orientation_seconds+=time.perf_counter()-t
 def extract(self,path,options=None,callback=None):
  with self._lock:return self._extract(path,options or {},callback)
 def _extract(self,path,options,callback):
  self._cancel.clear();start=time.perf_counter();self.deadline=start+float(options.get('timeout',self.config['timeout']));self.callback=callback;self.orientation_seconds=0;self.orientation_review_seconds=0;self.direction_initialization_seconds=0;self.ocr_seconds=0;self.ocr_initialization_seconds=0;self.options=options
  path=Path(path);self.fmt='unknown';self.doc={'schema_version':'1.0','document_id':None,'source':{'filename':path.name,'format':'unknown'},'status':'failed','blocks':[],'pages':[],'warnings':[],'processing_info':{'engine_version':VERSION,'offset_unit':'unicode_codepoint','config':{k:v for k,v in self.config.items() if k!='password'}}}
  try:
   if path.stat().st_size>self.config['max_file_bytes']:raise ValueError('FILE_SIZE_LIMIT')
   digest=hashlib.sha256()
   with path.open('rb') as f:
    while chunk:=f.read(1048576):digest.update(chunk);self.check()
   self.doc['document_id']='sha256:'+digest.hexdigest();self.fmt=detect(path);self.doc['source']['format']=self.fmt
   if options.get('mode','auto') not in ('auto','native_only','force_ocr'):raise ValueError('INVALID_MODE')
   if options.get('language','ch-en') not in ('ch-en','zh','en'):raise ValueError('UNSUPPORTED_LANGUAGE')
   if self.fmt=='pdf':self.pdf(path)
   elif self.fmt=='docx':self.docx(path)
   elif self.fmt=='rtf':
    from striprtf.striprtf import rtf_to_text
    self.block(rtf_to_text(path.read_bytes().decode('latin1')) ,{'kind':'structure','part':'rtf','path':'body'});self.warn('RTF_LAYOUT_LIMITED','RTF 仅提取文本，图片及复杂对象未处理')
   elif self.fmt=='html':
    from lxml import html
    raw=path.read_bytes()
    from charset_normalizer import from_bytes
    detected=from_bytes(raw).best();tree=html.fromstring(str(detected) if detected else raw);[e.drop_tree() for e in tree.xpath('//script|//style')];self.block(tree.text_content(),{'kind':'structure','part':'html','path':'body'});self.warn('HTML_OBJECTS_SKIPPED','HTML 文本提取，不加载外链或嵌入图片')
   elif self.fmt in ('txt','md'):self.text(path)
   elif self.fmt=='image':self.image(path)
   else:self.doc['status']='unsupported';self.warn('UNSUPPORTED_FORMAT','不支持或无法确认的文件签名')
   if self.doc['status']!='unsupported':
    failed=any(p['status']=='failed' for p in self.doc['pages']);skipped=any(p['status']=='skipped' for p in self.doc['pages'])
    self.doc['status']='partial' if failed or skipped or any(w['code'] in ('CONTENT_SKIPPED','DOC_OBJECTS_UNVERIFIED') for w in self.doc['warnings']) else ('completed_with_warnings' if self.doc['warnings'] else 'completed')
  except Stop as e:
   self.doc['status']='cancelled' if str(e)=='CANCELLED' else ('partial' if self.doc['blocks'] else 'failed');self.warn(str(e),'处理已取消或超过时间限制')
  except MemoryError:raise
  except Exception as e:
   msg=str(e);password=any(x in msg.lower() for x in ('password','encrypted','encryption','incorrectpassword'))
   self.doc['status']='needs_password' if password else ('partial' if self.doc['blocks'] else 'failed')
   self.warn('NEEDS_PASSWORD' if password else 'EXTRACTION_FAILED',type(e).__name__+': '+re.sub(r'[A-Za-z]:[\\/][^\s]*','[path]',msg)[:350])
  self.finalize()
  self.doc['processing_info'].update(elapsed_seconds=round(time.perf_counter()-start,6),ocr_seconds=round(max(0,self.ocr_seconds),6),ocr_initialization_seconds=round(self.ocr_initialization_seconds,6),orientation_seconds=round(max(0,self.orientation_seconds-self.orientation_review_seconds-self.direction_initialization_seconds),6),orientation_review_seconds=round(self.orientation_review_seconds,6),orientation_initialization_seconds=round(self.direction_initialization_seconds,6),block_count=len(self.doc['blocks']),page_count=len(self.doc['pages']))
  if callback:callback({'event':'complete','status':self.doc['status'],'processing_info':self.doc['processing_info']})
  return self.doc
 def wanted(self,n):
  ranges=self.options.get('pages')
  if not ranges:return True
  if isinstance(ranges,list):return n in ranges
  for r in ranges.split(','):
   a,_,b=r.partition('-')
   if int(a)<=n<=int(b or a):return True
  return False
 def text(self,path):
  text,encoding,inferred=decode_text(path.read_bytes(),self.options.get('encoding'))
  if inferred:self.warn('ENCODING_UNCERTAIN','非 UTF-8 编码为推断结果，请核对',encoding=encoding)
  self.doc['source']['encoding']=encoding;offset=0
  for n,line in enumerate(text.splitlines(keepends=True),1):
   self.check();self.block(line.rstrip('\r\n'),{'kind':'text','line':n,'offset':offset});offset+=len(line)
 def image(self,path):
  with Image.open(path) as im:
   if getattr(im,'n_frames',1)>self.config['max_pages']:raise ValueError('PAGE_LIMIT')
   for n,frame in enumerate(ImageSequence.Iterator(im),1):
    self.check();p=self.page(n,size=list(frame.size),rotation=0,method='ocr')
    if not self.wanted(n) or self.options.get('mode')=='native_only':p['status']='skipped';self.warn('CONTENT_SKIPPED','图片页未进行 OCR',page=n);continue
    try:self.ocr(frame.copy(),{'kind':'image','page':n},n)
    except (Stop,MemoryError):raise
    except Exception as e:p['status']='failed';self.warn('PAGE_FAILED',type(e).__name__+': '+str(e)[:150],page=n)
 def pdf(self,path):
  import pypdfium2 as pdfium
  from .orientation import pdf_converter,pdf_box,native_direction,rotate_box
  with pdfium.PdfDocument(str(path),password=self.options.get('password')) as pdf:
   if len(pdf)>self.config['max_pages']:raise ValueError('PAGE_LIMIT')
   for i in range(len(pdf)):
    self.check();n=i+1
    with closing(pdf[i]) as page:
     w,h=page.get_size();p=self.page(n,size=[w,h],rotation=page.get_rotation(),display_rotation=0)
     if not self.wanted(n):p['status']='skipped';self.warn('CONTENT_SKIPPED','页范围之外',page=n);continue
     before=len(self.doc['blocks'])
     try:
      converter=pdf_converter(page)
      with closing(page.get_textpage()) as tp:
       chars=[]
       for j in range(tp.count_chars()):
        self.check();c=tp.get_text_range(j,1)
        if c and c not in '\r\n':chars.append((c,pdf_box(tp.get_charbox(j),converter)))
       text=''.join(c for c,box in chars);bad=quality_bad(text)
       native_orientation=native_direction(tp,converter)
      image_boxes=[]
      try:
       for obj in page.get_objects(filter=[pdfium.raw.FPDF_PAGEOBJ_IMAGE]):
        box=pdf_box(obj.get_bounds(),converter);box=[max(0,min(1,v)) for v in box]
        if box[2]>box[0] and box[3]>box[1]:image_boxes.append(box)
      except MemoryError:raise
      except Exception:self.warn('PDF_IMAGE_ANALYSIS_FAILED','页面图像分析不完整',page=n)
      coverage=sum((b[2]-b[0])*(b[3]-b[1]) for b in image_boxes)
      mode=self.options.get('mode','auto');scan=mode=='force_ocr' or not text.strip() or bad or coverage>=.75
      need=scan or bool(image_boxes);correction=native_orientation['correction_clockwise'] if not scan or mode=='native_only' else 0
      p.update(native_characters=len(text),image_coverage=min(1,coverage),native_quality_suspect=bad)
      if not scan or mode=='native_only':
       p['orientation']=native_orientation;p['display_rotation']=correction
       if not native_orientation['reliable'] and chars:self.warn('NATIVE_DIRECTION_UNCERTAIN','原生文字方向不一致或文字过少，保留显示方向',page=n)
      dw,dh=(h,w) if correction in (90,270) else (w,h)
      lines=group_lines([(c,tuple(v*(dw if k%2==0 else dh) for k,v in enumerate(rotate_box(box,correction)))) for c,box in chars],dw,dh)
      native=[]
      if mode!='force_ocr' and not bad:
       for text,bbox in lines:
        block=self.block(text,{'kind':'page','page':n,'bbox':rotate_box(bbox,(-correction)%360)},engine='pdfium')
        if block:native.append(block)
      if bad:self.warn('PDF_TEXT_LAYER_SUSPECT','文字层包含异常字符或重复，已尝试重新识别',page=n)
      if need:
       if mode=='native_only':p['status']='skipped';self.warn('CONTENT_SKIPPED','页面有待识别内容，native_only 未运行 OCR',page=n)
       else:
        scale=self.config['dpi']/72
        if w*h*scale*scale>self.config['max_pixels']:scale=(self.config['max_pixels']/(w*h))**.5;self.warn('RENDER_DPI_REDUCED','页面像素受限，降低渲染分辨率',page=n)
        bitmap=page.render(scale=scale)
        try:
         image=bitmap.to_pil().copy()
         if scan:self.ocr(image,{'kind':'page','page':n},n,native=native)
         else:
          # Merge overlapping image bounds so repeated images are not recognized twice.
          regions=[]
          for box in image_boxes:
           merged=box
           changed=True
           while changed:
            changed=False
            for old in regions[:]:
             if overlap(merged,old)>0:
              merged=[min(merged[0],old[0]),min(merged[1],old[1]),max(merged[2],old[2]),max(merged[3],old[3])];regions.remove(old);changed=True
           regions.append(merged)
          p['ocr_regions']=regions
          for box in regions:
           iw,ih=image.size;x0,y0,x1,y1=box;crop=(max(0,int(x0*iw)),max(0,int(y0*ih)),min(iw,math.ceil(x1*iw)),min(ih,math.ceil(y1*ih)))
           if crop[2]<=crop[0] or crop[3]<=crop[1]:continue
           actual=[crop[0]/iw,crop[1]/ih,crop[2]/iw,crop[3]/ih]
           self.ocr(image.crop(crop),{'kind':'page','page':n},n,native=native,region=actual)
        finally:bitmap.close()
        p['method']='hybrid' if native else 'ocr'
      else:p['method']='native'
      correction=p['display_rotation'];p['display_size']=[h,w] if correction in (90,270) else [w,h]
      new=self.doc['blocks'][before:]
      for block in new:
       loc=block['locator'];loc['source_bbox']=list(loc['bbox']);loc['bbox']=rotate_box(loc['bbox'],correction)
      self.doc['blocks'][before:]=reading_order(new)
      for block in new:
       loc=block['locator'];loc['display_bbox']=loc['bbox'];loc['bbox']=loc['source_bbox']
      p['block_count']=len(new)
      if not new:p['status']='blank_or_unrecognized';self.warn('PAGE_EMPTY_UNVERIFIED','页面无文本，需人工确认空白或识别失败',page=n)
      if self.callback:self.callback({'event':'page','page':p})
     except (Stop,MemoryError):raise
     except Exception as e:p['status']='failed';self.warn('PAGE_FAILED',type(e).__name__+': '+str(e)[:150],page=n)
 def docx(self,path):
  parser=ET.XMLParser(resolve_entities=False,no_network=True,huge_tree=False)
  with zipfile.ZipFile(path) as z:
   if sum(i.file_size for i in z.infolist())>self.config['max_unpacked_bytes']:raise ValueError('ZIP_EXPANSION_LIMIT')
   names=set(z.namelist());numbering={};abstract={};counters={};styles={}
   def xml(name):return ET.fromstring(z.read(name),parser)
   if 'word/styles.xml' in names:
    for st in xml('word/styles.xml').findall(W+'style'):
     sid=st.get(W+'styleId');styles[sid]=st.find('w:pPr/w:numPr',NS)
   if 'word/numbering.xml' in names:
    nr=xml('word/numbering.xml')
    for a in nr.findall(W+'abstractNum'):
     levels={}
     for l in a.findall(W+'lvl'):
      def val(k,default=''):
       e=l.find(W+k);return e.get(W+'val',default) if e is not None else default
      levels[int(l.get(W+'ilvl'))]={'start':int(val('start','1')),'fmt':val('numFmt','decimal'),'text':val('lvlText','%1.')}
     abstract[a.get(W+'abstractNumId')]=levels
    for n in nr.findall(W+'num'):
     aid=n.find(W+'abstractNumId');numbering[n.get(W+'numId')]=abstract.get(aid.get(W+'val'),{}) if aid is not None else {}
     if n.find(W+'lvlOverride') is not None:self.warn('NUMBERING_OVERRIDE_UNVERIFIED','编号覆盖定义需人工核对')
   def ptext(p):
    out=[]
    for e in p.iter():
     if any(a.tag in (W+'del',W+'moveFrom') for a in e.iterancestors()):continue
     if e.tag==W+'t':out.append(e.text or '')
     elif e.tag==W+'tab':out.append('\t')
     elif e.tag in (W+'br',W+'cr'):out.append('\n')
     elif e.tag==W+'noBreakHyphen':out.append('\u2011')
    return ''.join(out)
   def paragraph(p,part,xpath,role):
    # Textboxes are walked separately, so do not duplicate their text in outer paragraph.
    clone=ET.fromstring(ET.tostring(p))
    for box in clone.findall('.//w:txbxContent',NS):box.getparent().remove(box)
    text=ptext(clone);r=role;num=p.find('w:pPr/w:numPr',NS)
    if num is None:
     st=p.find('w:pPr/w:pStyle',NS)
     if st is not None:num=styles.get(st.get(W+'val'))
    if num is not None:
     idel=num.find(W+'numId');lel=num.find(W+'ilvl');nid=idel.get(W+'val') if idel is not None else '0';level=int(lel.get(W+'val')) if lel is not None else 0
     spec=numbering.get(nid,{}).get(level);r='list_item'
     if spec:
      key=(part,nid,level);counters[key]=counters.get(key,spec['start']-1)+1
      for k in list(counters):
       if k[:2]==key[:2] and k[2]>level:del counters[k]
      prefix=spec['text']
      for j in range(level+1):
       sp=numbering.get(nid,{}).get(j,{});v=counters.get((part,nid,j),sp.get('start',1));prefix=prefix.replace('%'+str(j+1),format_number(v,sp.get('fmt','decimal')))
      text=prefix+' '+text
     elif nid!='0':self.warn('NUMBERING_UNRESOLVED','自动编号未解析',part=part,path=xpath)
    self.block(text,{'kind':'structure','part':part,'path':xpath},r,engine='ooxml')
    for k,box in enumerate(p.findall('.//w:txbxContent',NS)):walk(box,part,xpath+f'/textbox[{k+1}]','textbox')
   def walk(node,part,xpath,role='paragraph'):
    for i,c in enumerate(node):
     self.check();tag=ET.QName(c).localname;loc=xpath+f'/{tag}[{i+1}]'
     if tag in ('del','moveFrom'):continue
     if tag=='p':paragraph(c,part,loc,role)
     elif tag=='tbl':
      rows=[]
      for ri,row in enumerate(c.findall(W+'tr')):
       cells=[]
       for ci,cell in enumerate(row.findall(W+'tc')):
        t='\n'.join(ptext(p) for p in cell.findall(W+'p'));span=cell.find('w:tcPr/w:gridSpan',NS);merge=cell.find('w:tcPr/w:vMerge',NS)
        cells.append({'row':ri,'column':ci,'text':t,'column_span':int(span.get(W+'val')) if span is not None else 1,'vertical_merge':merge.get(W+'val','continue') if merge is not None else None})
        for k,tbl in enumerate(cell.findall(W+'tbl')):walk_container=ET.Element('container');walk_container.append(ET.fromstring(ET.tostring(tbl)));walk(walk_container,part,loc+f'/row[{ri}]/cell[{ci}]/nested[{k}]',role)
       rows.append(cells)
      self.block('\n'.join('\t'.join(cell['text'] for cell in row) for row in rows),{'kind':'structure','part':part,'path':loc},'table',engine='ooxml',table={'rows':rows})
     else:walk(c,part,loc,role)
   parts=['word/document.xml']+sorted(n for n in names if re.match(r'word/(header\d+|footer\d+|footnotes|endnotes|comments)\.xml$',n))
   for part in parts:
    tree=xml(part);role=next((r for s,r in [('header','header'),('footer','footer'),('footnotes','footnote'),('endnotes','endnote'),('comments','comment')] if s in part),'paragraph');walk(tree,part,'',role)
    if tree.findall('.//w:altChunk',NS):self.warn('CONTENT_SKIPPED','嵌入外部内容 altChunk 未提取',part=part)
    relpath=posixpath.dirname(part)+'/_rels/'+posixpath.basename(part)+'.rels'
    rels={}
    if relpath in names:
     for rel in xml(relpath):
      if rel.get('TargetMode')!='External':rels[rel.get('Id')]=posixpath.normpath(posixpath.join(posixpath.dirname(part),rel.get('Target','')))
    seen=set()
    for el in tree.xpath('.//a:blip|.//v:imagedata',namespaces=NS):
     rid=el.get('{'+NS['r']+'}embed') or el.get('{'+NS['r']+'}id');target=rels.get(rid)
     if not target or target in seen:continue
     seen.add(target);loc={'kind':'structure','part':part,'path':tree.getroottree().getpath(el),'relationship_id':rid,'image_part':target}
     if self.options.get('mode')=='native_only':self.warn('CONTENT_SKIPPED','Word 图片未进行 OCR',part=part);continue
     try:
      with Image.open(io.BytesIO(z.read(target))) as im:self.ocr(im,loc)
     except Stop:raise
     except Exception as e:self.warn('CONTENT_SKIPPED','无法识别嵌入图片: '+type(e).__name__,part=part)
    if tree.xpath('.//w:object|.//w:drawing//a:graphicData[not(.//a:blip)]',namespaces=NS):self.warn('WORD_OBJECT_UNVERIFIED','复杂绘图或嵌入对象需人工核对',part=part)
   if any(n.startswith('word/embeddings/') for n in names):self.warn('CONTENT_SKIPPED','嵌入附件不自动递归处理')
 def finalize(self):
  blocks=self.doc['blocks'];offset=0;chunks=[];previous=None
  for i,b in enumerate(blocks):
   b['order']=i+1
   # Search normalization is derived and traceable to original codepoint indices.
   if self.options.get('include_search_metadata',True):
    chars=[];mapping=[]
    for j,ch in enumerate(b['text']):
     for c in unicodedata.normalize('NFKC',ch).casefold():chars.append(c);mapping.append(j)
    b['search_text']=''.join(chars);b['search_map']=mapping;b['search_normalization']='nfkc-casefold-per-codepoint-v1'
   if b['type'] in ('header','footer','comment') and not self.options.get('include_auxiliary',False):b['export_range']=None;continue
   page=b['locator'].get('page')
   sep=('\n\f\n' if page is not None and previous is not None and page!=previous else '\n\n') if chunks else ''
   chunks.append(sep);offset+=len(sep);b['export_range']=[offset,offset+len(b['text'])];chunks.append(b['text']);offset+=len(b['text']);previous=page
  self.doc['text']=''.join(chunks)
  self.doc['export_policy']={'encoding':'UTF-8','bom':False,'newline':'LF','include_auxiliary':self.options.get('include_auxiliary',False),'offset_unit':'unicode_codepoint'}
def format_number(n,fmt):
 if fmt=='bullet':return '•'
 if fmt in ('lowerLetter','upperLetter'):
  s='';v=n
  while v>0:v,r=divmod(v-1,26);s=chr(97+r)+s
  return s.upper() if fmt=='upperLetter' else s
 if fmt in ('lowerRoman','upperRoman'):
  s='';v=n
  for a,b in [(1000,'M'),(900,'CM'),(500,'D'),(400,'CD'),(100,'C'),(90,'XC'),(50,'L'),(40,'XL'),(10,'X'),(9,'IX'),(5,'V'),(4,'IV'),(1,'I')]:
   while v>=a:s+=b;v-=a
  return s.lower() if fmt=='lowerRoman' else s
 if fmt in ('chineseCounting','chineseCountingThousand') and 0<n<100:
  ds='零一二三四五六七八九';return ds[n] if n<10 else (ds[n//10] if n>=20 else '')+'十'+(ds[n%10] if n%10 else '')
 return str(n)
def normalized_line(text):
 return ''.join(unicodedata.normalize('NFKC',text).split())

def decode_text(data, encoding=None):
 if encoding:return data.decode(encoding),encoding,False
 if data.startswith(b'\xef\xbb\xbf'):return data.decode('utf-8-sig'),'utf-8-sig',False
 if data.startswith((b'\xff\xfe',b'\xfe\xff')):return data.decode('utf-16'),'utf-16',False
 try:return data.decode('utf-8'),'utf-8',False
 except UnicodeDecodeError:
  from charset_normalizer import from_bytes
  best=from_bytes(data).best()
  if best is None:raise ValueError('UNKNOWN_ENCODING')
  return data.decode(best.encoding),best.encoding,True

def detect(path):
 with path.open('rb') as f:b=f.read(4096)
 if b.startswith(b'%PDF-') or (path.suffix.lower()=='.pdf' and b'%PDF-' in b[:1024]):return 'pdf'
 if b.startswith(b'PK'):
  try:
   with zipfile.ZipFile(path) as z:return 'docx' if 'word/document.xml' in z.namelist() else 'unknown'
  except zipfile.BadZipFile:return 'unknown'
 if b.startswith(bytes.fromhex('d0cf11e0a1b11ae1')):return 'doc'
 if b.lstrip().startswith(b'{\\rtf'):return 'rtf'
 if b.lstrip().lower().startswith((b'<html',b'<!doctype html')):return 'html'
 if b.startswith((b'\x89PNG',b'\xff\xd8',b'BM',b'II*\x00',b'MM\x00*',b'II+\x00',b'MM\x00+')):return 'image'
 if b.startswith(b'RIFF') and b[8:12]==b'WEBP':return 'image'
 if path.suffix.lower() in ('.txt','.md'):return path.suffix.lower()[1:]
 return 'unknown'
def quality_bad(t):
 t=re.sub(r'\s','',t)
 if not t:return False
 return sum(c=='\ufffd' or unicodedata.category(c) in ('Co','Cn','Cc') for c in t)/len(t)>.03 or bool(re.search(r'(.)\1{12}',t))
def overlap(a,b):
 area=max(0,min(a[2],b[2])-max(a[0],b[0]))*max(0,min(a[3],b[3])-max(a[1],b[1]));den=min(max(0,a[2]-a[0])*max(0,a[3]-a[1]),max(0,b[2]-b[0])*max(0,b[3]-b[1]));return area/den if den else 0

def group_lines(chars,w,h):
 lines=[]
 for c,box in sorted(chars,key=lambda x:(round(x[1][1]/3),x[1][0])):
  x0,y0,x1,y1=box;cy=(y0+y1)/2;ht=max(1,y1-y0);found=None
  for line in reversed(lines[-12:]):
   if abs(cy-line['cy'])<max(3,max(ht,line['height'])*.7):found=line;break
  if found is None:found={'cy':cy,'height':ht,'chars':[]};lines.append(found)
  found['chars'].append((c,box))
 out=[]
 for line in lines:
  ordered=sorted(line['chars'],key=lambda x:x[1][0]);segments=[];seg=[];last=None
  for c,b in ordered:
   if last is not None and b[0]-last>max(20,line['height']*2):
    if seg:segments.append(seg)
    seg=[]
   seg.append((c,b));last=b[2]
  if seg:segments.append(seg)
  for seg in segments:
   text=''.join(c for c,b in seg).strip()
   if not text:continue
   bs=[b for c,b in seg];bbox=[max(0,min(b[0] for b in bs)/w),max(0,min(b[1] for b in bs)/h),min(1,max(b[2] for b in bs)/w),min(1,max(b[3] for b in bs)/h)];out.append((text,bbox))
 return out

def reading_order(blocks):
 if len(blocks)<2:return blocks
 # Detect a persistent vertical gutter. Wide titles remain above column bands.
 candidates=[.4,.45,.5,.55,.6];best=None
 for x in candidates:
  left=[b for b in blocks if b['locator']['bbox'][2]<x];right=[b for b in blocks if b['locator']['bbox'][0]>x]
  crossing=[b for b in blocks if b['locator']['bbox'][0]<=x<=b['locator']['bbox'][2]]
  if len(left)>=3 and len(right)>=3 and len(crossing)<len(blocks)*.25:best=(left,right,crossing);break
 key=lambda b:(round(b['locator']['bbox'][1],3),b['locator']['bbox'][0])
 if best:
  left,right,cross=best;top=min(min(b['locator']['bbox'][1] for b in left),min(b['locator']['bbox'][1] for b in right));head=[b for b in cross if b['locator']['bbox'][1]<top]
  return sorted(head,key=key)+sorted(left,key=key)+sorted(right,key=key)+sorted([b for b in cross if b not in head],key=key)
 return sorted(blocks,key=key)

