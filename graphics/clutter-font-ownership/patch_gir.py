#!/usr/bin/python3
"""Correct one ownership annotation, preserving all other GIR bytes."""
import argparse
from pathlib import Path
import xml.etree.ElementTree as ET
CORE='{http://www.gtk.org/introspection/core/1.0}'
C='{http://www.gtk.org/introspection/c/1.0}'
def correct(raw):
 root=ET.fromstring(raw)
 nodes=[n for n in root.iter(CORE+'method') if n.get(C+'identifier')=='clutter_text_get_font_description']
 if len(nodes)!=1:raise ValueError('exactly one Clutter.Text getter required')
 ret=nodes[0].find(CORE+'return-value')
 if ret is None or ret.get('transfer-ownership')!='full':raise ValueError('known full-transfer defect not present')
 marker=b'c:identifier="clutter_text_get_font_description"';pos=raw.find(marker)
 if pos<0 or raw.count(marker)!=1:raise ValueError('unique original method identifier required')
 start=raw.rfind(b'<method ',0,pos);end=raw.index(b'</method>',pos)+len(b'</method>')
 if start<0:raise ValueError('original method block required')
 block=raw[start:end];a=b'<return-value transfer-ownership="full"';b=b'<return-value transfer-ownership="none"'
 if block.count(a)!=1:raise ValueError('one known original return transfer required')
 result=raw[:start]+block.replace(a,b,1)+raw[end:]
 # Compare complete XML semantics, allowing exactly this one changed attribute.
 ret.set('transfer-ownership','none')
 if ET.tostring(root)!=ET.tostring(ET.fromstring(result)):raise ValueError('unrelated GIR semantics changed')
 return result
if __name__=='__main__':
 p=argparse.ArgumentParser();p.add_argument('source',type=Path);p.add_argument('output',type=Path);a=p.parse_args();raw=correct(a.source.read_bytes())
 with a.output.open('xb') as f:f.write(raw)
