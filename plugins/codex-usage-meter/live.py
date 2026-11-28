"""Window matching only. Visible text never supplies model-token statistics."""
import re


def visible_reply(text,prompt):
    clean=re.sub(r'\s+','',text)
    anchor=re.sub(r'\s+','',prompt or '')
    if len(anchor)<12:return None
    anchor=anchor[-120:]
    where=clean.rfind(anchor)
    if where<0:return None
    return clean[where+len(anchor):]
