import unittest
from unittest.mock import patch, Mock
from tempfile import TemporaryDirectory
from pathlib import Path
from types import SimpleNamespace
from batond import checked, views, uia
from batond.executor import Executor, Halt, build_steps, _norm_expect
from batond.stage import Stage


def tree(label='Save'):
    els = [uia.El(i, role, name, (0,0,10,10), depth=d) for i,(role,name,d) in enumerate([
        ('button','Toolbar',1), ('document','Page',1), ('text','Body',2),
        ('button',label,3), ('button','Outside',1)],1)]
    return uia.Snapshot(1,'Window','app',els,0)


class Checks(unittest.TestCase):
    def setUp(self):
        self.ex = Executor(Stage())
        self.ex.cur = SimpleNamespace(pin=(1,2))
        for key, value in [('window_pid',2), ('foreground',1), ('top_windows',[])]:
            m = patch.object(uia,key,return_value=value)
            m.start()
            self.addCleanup(m.stop)

    def test_scope(self):
        v = views.render(tree(),'document',True)
        self.assertIn('[4] button', v)
        for name in ['Toolbar','Body','Outside']:
            self.assertNotIn(name,v)
        token = v.splitlines()[0].split('view=')[1]
        delta = views.render(tree('Done'),'document',True,token,changes=True)
        self.assertIn('1 new or changed, 1 removed',delta)
        self.assertNotIn('Page',delta)
        with self.assertRaises(ValueError):
            views.render(tree(),since=token,changes=True)

    def test_any(self):
        self.assertTrue(self.ex.check(_norm_expect({'any':['missing',{'visible':'Save'}]}),tree())[0])
        self.assertFalse(self.ex.check({'ready':True}, tree('Loading...'))[0])
        for bad in [[],[{}],[{'unknown':1}],[{'changed':True}]]:
            with self.assertRaises(ValueError):
                _norm_expect({'any':bad})

    def test_pin(self):
        with patch.object(uia,'foreground',return_value=77), patch('batond.hands.press') as press:
            with self.assertRaises(Halt):
                self.ex._do(self.ex.cur,build_steps([dict(do='press',keys='enter')])[0])
            press.assert_not_called()
        with patch.object(uia,'window_pid',return_value=99):
            self.assertTrue(self.ex._input_abort())
        with patch.object(uia,'point_root',return_value=7):
            with self.assertRaises(Halt):
                self.ex._check_pointer()

    def test_wait(self):
        with patch.object(uia,'snapshot',side_effect=[tree('Loading'),tree(),tree(),tree(),tree(),tree()]):
            snap, ok = views.settle(1,2,lambda:None)
            self.assertTrue(ok)
            self.assertEqual(snap.els[3].name,'Save')
        with patch.object(uia,'snapshot',return_value=tree('Loading')):
            self.assertFalse(views.settle(1,.1,lambda:None)[1])

    def test_checked(self):
        token = views.render(tree()).splitlines()[0].split('view=')[1]
        for step in [dict(do='launch',target='calc'),dict(do='click',target={'x':50,'y':30})]:
            with self.assertRaises(ValueError):
                checked.execute(self.ex,'test',[step],token,True,False,1,'')
        with patch.object(uia,'snapshot',return_value=tree('Done')), \
                patch.object(uia,'top_windows',side_effect=[[],[(44,'Dialog','app')]]), \
                patch.object(self.ex.hand,'arm'), patch.object(self.ex.hand,'disarm'), \
                patch('batond.hands.release_modifiers'):
            r = checked.execute(self.ex,'test',[dict(do='wait',expect={'text':'Done'})],token,True,False,1,'')
            self.assertEqual(r['status'],'done',r)
            self.assertIn('New window: Dialog',r['observation'])
            self.assertIn('1 new or changed',r['observation'])

    def test_hint(self):
        with TemporaryDirectory() as folder, patch.object(checked,'_path',Path(folder)/'h.json'):
            step = build_steps([dict(do='fill',target='Name',text='secret')])[0]
            it = SimpleNamespace(steps=[step],amendments=[])
            step.status = 'blocked'
            checked.procedure('test','record',it,dict(status='blocked'))
            step.status = 'done'
            checked.procedure('test','record',it,dict(status='done'))
            record = checked.procedure('test')
            self.assertIn('blocked',record)
            self.assertIn('"successes": 1',record)
            self.assertNotIn('secret',record)
            checked.procedure('test','forget')
            self.assertIn('No such',checked.procedure('test'))

