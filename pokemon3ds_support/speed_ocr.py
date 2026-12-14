"""OCR of host status-bar speed only. Pokémon checks always use RAM."""
import json,sys
from PIL import Image
import numpy as np
from rapidocr_onnxruntime import RapidOCR
path=sys.argv[1];geometry=json.loads(sys.argv[2]);im=Image.open(path).convert('RGB')
x,y,w,h=[int(geometry[k]) for k in ('x','y','width','height')]
im=im.crop((max(0,x),max(0,y+h-40),min(im.width,x+w),min(im.height,y+h)))
im=im.resize((im.width*3,im.height*3))
engine=RapidOCR(width_height_ratio=-1,use_angle_cls=False,det_limit_side_len=4096,det_limit_type='max',det_model_path=None)
result,_=engine(np.asarray(im))
# Keep all OCR rows.  Filtering here discarded useful evidence when RapidOCR
# read the small label as a near-match (for example ``Speecl``); parse_speed
# remains fail-closed and accepts only the full bounded Speed/status grammar.
print(json.dumps([{'text':text,'confidence':float(score),
                   'box':box.tolist() if hasattr(box,'tolist') else box}
                  for box,text,score in (result or [])]))
