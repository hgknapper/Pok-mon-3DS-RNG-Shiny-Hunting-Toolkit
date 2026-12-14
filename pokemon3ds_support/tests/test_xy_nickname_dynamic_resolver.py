import struct, unittest
from pokemon3ds_support.research.xy_nickname_dynamic_resolver import resolve,ANCHOR

class ResolverTests(unittest.TestCase):
    def mem(self, state='YES', profile='XY_Y_1.5'):
        obj, rec = 0x082B3D7C, 0x082B48F4
        d={ANCHOR:struct.pack('<I',obj),obj:struct.pack('<I',0x0059BAE8),
           obj-0x38:struct.pack('<I',rec),rec:struct.pack('<I',obj),
           rec+0x10:struct.pack('<I',2),rec+0x14:bytes((0 if state=='YES' else 1,)),
           rec+0x15:bytes((1 if state=='YES' else 0,))}
        def read(a,n):
            for k,v in d.items():
                if k<=a and a+n<=k+len(v): return v[a-k:a-k+n]
            return b'\0'*n
        return read,profile
    def test_yes_no(self):
        for s in ('YES','NO'):
            r=resolve(*self.mem(s)); self.assertEqual(r['state'],s)
    def test_bad_backlink_fails_closed(self):
        read,_=self.mem(); old=read
        def bad(a,n):
            if a==0x082B48F4:return struct.pack('<I',0x082B3D80)
            return old(a,n)
        self.assertEqual(resolve(bad)['state'],'UNKNOWN')
    def test_revision(self): self.assertEqual(resolve(*self.mem('YES','X'))['state'],'UNKNOWN')
    def test_uninitialized_is_distinct(self):
        read,_=self.mem('YES')
        # Replace both flags with zero while retaining valid pointers/count.
        base=read
        def zero(a,n):
            if a in (0x082B48F4+0x14,0x082B48F4+0x15): return b'\0'*n
            return base(a,n)
        self.assertEqual(resolve(zero)['state'],'CURSOR_UNINITIALIZED')

if __name__=='__main__': unittest.main()
