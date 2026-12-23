from test_agent_context import ContextCase

class Impact(ContextCase):
    def test_webcam_interval(self):
        from stream_core.edit_dependencies import components,impact
        def c(a=4322.3,b=4329.5,**kwargs):
            e=dict(id='rat',keep=[dict(**{'in':4320},out=4330)],webcams=[{'id':'camera','in':a,'out':b}],**kwargs)
            return components({'episodes':[e]},'rat',self.meta,base=self.root)
        menu=impact(c(),c(4324,4325.8))
        self.assertEqual(menu['changed'],['webcam'])
        self.assertEqual(menu['ids'],['camera'])
        self.assertFalse(menu['edges'] or menu['full_review'])
        gain=impact(c(),c(source_gain_db=3))
        self.assertTrue(gain['picture_same'] and not gain['sound_same'])
        self.assertFalse(impact(c(),c(chapters=['new']))['render_picture'])
