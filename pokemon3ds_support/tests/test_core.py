import socket
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from pokemon3ds_support.rsp import GDB
from pokemon3ds_support.detection import detect, trainer_xy

class FakeSocket:
    def __init__(self, replies):
        self.stream = bytearray(replies)
        self.sent = []
    def recv(self,n):
        result = bytes(self.stream[:n]); del self.stream[:n]; return result
    def sendall(self,value): self.sent.append(value)
    def settimeout(self,value): pass
    def setsockopt(self,*args): pass
    def close(self): pass

def packet(data):
    return b'+$'+data+b'#'+f'{sum(data)&255:02x}'.encode()

class TransportTests(unittest.TestCase):
    def connect(self,wire):
        fake = FakeSocket(wire)
        with patch('socket.create_connection', return_value=fake):
            return GDB(),fake
    def test_fragmented_checksum_ack(self):
        g,s = self.connect(packet(b'01020304'))
        self.assertEqual(g.read(0x100000,4),b'\1\2\3\4')
        self.assertEqual(s.sent[-1],b'+')
    def test_reject_corruption(self):
        g,s = self.connect(b'+$0102#00')
        with self.assertRaisesRegex(IOError,'checksum'): g.read(0,2)
        self.assertEqual(s.sent[-1],b'-')
    def test_disconnect(self):
        g,s = self.connect(b'+$01')
        with self.assertRaises(ConnectionError): g.read(0,2)
    def test_short_response(self):
        g,s = self.connect(packet(b'01'))
        with self.assertRaisesRegex(IOError,'Short'): g.read(0,2)
    def test_memory_error(self):
        g,s = self.connect(packet(b'E01'))
        with self.assertRaisesRegex(IOError,'E01'): g.read(0,2)
    def test_no_mutations(self):
        g,s = self.connect(b'')
        for cmd in ('M100,1:00','c','s','Z0,100,4','k'):
            with self.assertRaises(ValueError): g.packet(cmd)
        self.assertEqual(s.sent,[])
    def test_chunking(self):
        g,s = self.connect(packet(b'0102')+packet(b'0304'))
        g.chunk_size=2
        self.assertEqual(g.read(0,4),b'\1\2\3\4')
    def test_select_resumes_azahar_pause(self):
        g,s = self.connect(packet(b'PacketSize=9800')+packet(b'T00thread:1;')+b'+')
        self.assertTrue(g.select()['execution_resumed'])
        self.assertEqual(s.sent[-1],b'$c#63')
        self.assertEqual(g.chunk_size,4096)
        self.assertFalse(g.selection_pending)
    def test_resume_requires_ack(self):
        g,s = self.connect(b'-')
        g.selection_pending=True
        with self.assertRaisesRegex(IOError,'resume'): g.resume_selection()
        self.assertTrue(g.selection_pending)

class DetectionTests(unittest.TestCase):
    def test_update_prevents_base_profile(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d); sd=root/'sd'; nand=root/'nand'
            sd.mkdir(); nand.mkdir()
            config=root/'config'; config.write_text(f'sdmc_directory={sd}\nnand_directory={nand}\n')
            log=root/'log'; log.write_text('Program ID: 0004000000055D00\n')
            self.assertEqual(detect(log,config)['profile'],'XY_X_1.0')
            content=sd/'Nintendo 3DS/a/b/title/0004000e/00055d00/content'
            content.mkdir(parents=True); (content/'00000000.app').write_bytes(b'update')
            self.assertIsNone(detect(log,config)['profile'])
    def test_missing_storage_is_unknown(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d); log=root/'log'; config=root/'config'
            log.write_text('Program ID: 0004000000055D00\n')
            config.write_text(f'sdmc_directory={root}/missing\nnand_directory={root}/also_missing\n')
            self.assertEqual(detect(log,config)['version'],'unknown')
    def test_save_size_guard(self):
        with tempfile.NamedTemporaryFile() as f:
            with self.assertRaises(ValueError): trainer_xy(f.name)

if __name__=='__main__': unittest.main()
