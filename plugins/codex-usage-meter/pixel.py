"""Original code-drawn pixel skin. No external image or font dependency."""
# Pigment selection: #F7F2E8 / #B5A19C. Dark text and intermediate tones are derived.
BG='#F7F2E8'; EDGE='#DDD0C8'; LIGHT='#FFFCF5'; FG='#514742'; MUTED='#75635E'
LCD='#EFE4DE'; INK='#514742'; GREEN='#A58A83'; ORANGE='#98613F'; CARD='#E9DDD5'; LINE='#B5A19C'
GLYPHS={
 '0':['01110','11011','11011','11011','11011','11011','01110'],
 '1':['00100','01100','00100','00100','00100','00100','01110'],
 '2':['11110','00011','00011','01110','11000','11000','11111'],
 '3':['11110','00011','00011','01110','00011','00011','11110'],
 '4':['11011','11011','11011','11111','00011','00011','00011'],
 '5':['11111','11000','11000','11110','00011','00011','11110'],
 '6':['01110','11000','11000','11110','11011','11011','01110'],
 '7':['11111','00011','00010','00110','00100','01100','01100'],
 '8':['01110','11011','11011','01110','11011','11011','01110'],
 '9':['01110','11011','11011','01111','00011','00011','01110'],
 '.':['0','0','0','0','0','1','1'], '-':['000','000','000','111','000','000','000'],
 '~':['00000','00000','01001','10110','00000','00000','00000'],
 'K':['10001','10010','10100','11000','10100','10010','10001'],
 'M':['10001','11011','10101','10101','10001','10001','10001'],
 'B':['11110','10001','10001','11110','10001','10001','11110'],
 '%':['11001','11010','00100','01000','10110','00110','00000'],
}


def digit_cells(value):
    return sum(len(GLYPHS.get(char, GLYPHS['-'])[0]) + 1 for char in str(value).upper())


def digits(canvas,x,y,value,scale=3,color=FG):
    for char in str(value).upper():
        glyph=GLYPHS.get(char,GLYPHS['-'])
        for row,bits in enumerate(glyph):
            for col,bit in enumerate(bits):
                if bit=='1':canvas.create_rectangle(x+col*scale,y+row*scale,x+(col+1)*scale,y+(row+1)*scale,fill=color,outline='')
        x+=(len(glyph[0])+1)*scale
    return x


def frame(canvas,width,height):
    canvas.create_rectangle(1,1,width-2,height-2,fill=BG,outline=EDGE,width=3)
    canvas.create_line(4,height-5,4,4,width-5,4,fill=LIGHT,width=2)
    canvas.create_line(width-5,5,width-5,height-5,5,height-5,fill=EDGE,width=2)
    for x,y in [(8,8),(width-12,8),(8,height-12),(width-12,height-12)]:
        canvas.create_rectangle(x,y,x+3,y+3,fill=EDGE,outline='')


def segments(canvas,x,y,width,percent,count=20):
    gap=3;cell=(width-(count-1)*gap)//count
    lit=round(max(0,min(100,percent or 0))*count/100)
    for i in range(count):
        left=x+i*(cell+gap)
        canvas.create_rectangle(left,y,left+cell,y+9,fill=GREEN if i<lit else EDGE,outline='')

def loading(canvas,x,y,phase,color=INK):
    for i in range(4):
        level=(i-phase)%4
        canvas.create_rectangle(x+i*14,y+(0 if level==0 else 4),x+i*14+8,y+(8 if level==0 else 12),
                                fill=color if level<2 else LINE,outline='')
