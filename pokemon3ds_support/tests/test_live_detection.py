"""Live identity is independent of speed/OCR and stale Azahar logs."""
import tempfile,unittest
from pathlib import Path
from unittest.mock import patch

from pokemon3ds_support.detection import detect_live,live_window_identity

X_WINDOW={'caption':'Azahar 2126.1.1 | Pokémon X','resourceClass':'org.azahar_emu.Azahar','id':'x'}

class LiveDetectionTests(unittest.TestCase):
    @staticmethod
    def query(**kwargs):return [dict(X_WINDOW)]

    def test_empty_log_uses_current_window_and_resolves_x15(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder);sd=root/'sd';nand=root/'nand';sd.mkdir();nand.mkdir()
            content=sd/'Nintendo 3DS/a/b/title/0004000e/00055d00/content'
            content.mkdir(parents=True);(content/'fixture.tmd').write_bytes(b'fixture')
            config=root/'qt-config.ini';config.write_text(f'sdmc_directory={sd}\nnand_directory={nand}\n')
            log=root/'azahar_log.txt';log.write_text('')
            evidence={'title_id':'0004000E00055D00'}
            with patch('pokemon3ds_support.detection.installed_revision',
                       return_value=('1.5','XY_X_1.5',evidence)):
                result=detect_live(log,config,self.query)
        self.assertEqual((result['game'],result['title_id']),('X','0004000000055D00'))
        self.assertEqual((result['version'],result['profile']),('1.5','XY_X_1.5'))
        self.assertTrue(result['live_identity_verified'])

    def test_detection_does_not_initialize_speed_or_ocr(self):
        with tempfile.TemporaryDirectory() as folder, \
             patch('pokemon3ds_support.speed.SpeedControl',side_effect=AssertionError('speed initialized')), \
             patch('pokemon3ds_support.speed.parse_speed',side_effect=AssertionError('OCR invoked')):
            root=Path(folder);sd=root/'missing-sd';nand=root/'missing-nand'
            config=root/'config';config.write_text(f'sdmc_directory={sd}\nnand_directory={nand}\n')
            result=detect_live(root/'empty-log',config,self.query)
        self.assertEqual(result['game'],'X')

    def test_missing_host_dependency_is_explicit(self):
        def missing(**kwargs):raise ModuleNotFoundError("No module named 'dbus'")
        with self.assertRaisesRegex(RuntimeError,"Host window detection dependency unavailable.*dbus"):
            live_window_identity(missing)

    def test_unknown_or_multiple_windows_fail_clearly(self):
        for windows in ([],[X_WINDOW,X_WINDOW],[{'caption':'Azahar 2126.1.1'}]):
            with self.subTest(windows=windows):
                with self.assertRaisesRegex(RuntimeError,'Expected one recognized Azahar game window'):
                    live_window_identity(lambda **kwargs:windows)

    def test_desktop_launcher_uses_portable_launch_script(self):
        source=(Path(__file__).resolve().parents[2]/'install-desktop.py').read_text()
        self.assertIn('launch.sh',source)
        self.assertIn('Path(__file__).resolve().parent',source)
        self.assertNotIn('/home/',source)

if __name__=='__main__':unittest.main()
