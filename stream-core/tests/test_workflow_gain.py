from test_agent_context import ContextCase

class Gain(ContextCase):
    def test_both_clocks(self):
        from stream_core.gain import compile_gain,gain_at
        src=[{'in':0,'at':0,'out':48000},{'in':96000,'out':144000,'at':0}]
        curve=compile_gain({'mix_gain_db':1,'source_gain_db':-2,'source_gain':[
            {'in':.1,'out':.8,'gain_db':-5,'ramp_in_ms':0},
            {'in':.6,'out':.9,'clock':'edit','gain_db':2}]},src,60)['tracks']
        self.assertAlmostEqual(gain_at(curve[0],4800),10**(-6/20))
        self.assertAlmostEqual(gain_at(curve[1],24000),10**(-1/20))
        self.assertAlmostEqual(gain_at(curve[1],35000),10**(.05))
        with self.assertRaises(ValueError):compile_gain({'source_gain_db':float('inf')},src,60)
