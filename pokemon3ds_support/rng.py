"""Gen6 RNG state models. Algorithm verified against X 1.0 ARM code.
State addresses and encounter consumption are separate research questions.
"""
import struct
MASK=0xFFFFFFFF

class MT19937:
    def __init__(self, words, index=0):
        if len(words)!=624 or not 0<=index<624 or any(not 0<=x<=MASK for x in words):
            raise ValueError('Invalid MT state')
        self.words=list(words); self.index=index
    @classmethod
    def from_bytes(cls,data):
        if len(data)!=2500: raise ValueError('MT state must be 2500 bytes')
        values=struct.unpack('<625I',data)
        return cls(values[1:],values[0])
    @classmethod
    def seeded(cls,seed):
        words=[seed&MASK]
        for i in range(1,624): words.append((1812433253*(words[-1]^(words[-1]>>30))+i)&MASK)
        return cls(words)
    def to_bytes(self): return struct.pack('<625I',self.index,*self.words)
    def copy(self):
        """Return an independent predictor at exactly the same virtual advance."""
        return type(self)(self.words,self.index)
    def outputs(self,count):
        if not isinstance(count,int) or count<0:raise ValueError('Output count must be nonnegative')
        return [self.next() for _ in range(count)]
    def next(self):
        i=self.index; j=(i+1)%624
        y=(self.words[i]&0x80000000)|(self.words[j]&0x7FFFFFFF)
        self.words[i]=self.words[(i+397)%624]^(y>>1)^(0x9908B0DF if y&1 else 0)
        y=self.words[i]; self.index=j
        y^=y>>11; y^=(y<<7)&0x9D2C5680; y^=(y<<15)&0xEFC60000; y^=y>>18
        return y&MASK

class TinyMT32:
    def __init__(self,words):
        if len(words)!=4 or any(not 0<=x<=MASK for x in words): raise ValueError('Invalid TinyMT state')
        self.words=list(words)
    @classmethod
    def from_bytes(cls,data): return cls(struct.unpack('<4I',data))
    def to_bytes(self): return struct.pack('<4I',*self.words)
    def next(self):
        a,b,c,d=self.words
        x=(a&0x7FFFFFFF)^b^c; x^=(x<<1)&MASK
        y=d^(d>>1)^x
        self.words=[b,c^((0x8F7011EE) if y&1 else 0),
                    (x^((y<<10)&MASK))^(0xFC78FF1F if y&1 else 0),y]
        t=(self.words[0]+(self.words[2]>>8))&MASK
        return y^t^(0x3793FDFF if t&1 else 0)

def distance(before,after,model,limit=100000):
    """Exact full-state match, never infers advances from an index alone."""
    rng=model.from_bytes(before)
    if rng.to_bytes()==after: return 0
    for n in range(1,limit+1):
        rng.next()
        if rng.to_bytes()==after: return n
    return None
