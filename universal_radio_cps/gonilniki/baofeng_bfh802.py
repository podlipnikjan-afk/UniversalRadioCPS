"""Baofeng BF-H802 (T6UV serija).

Iz uradnega »T6UV Series EN CPS« (dekompiliran .NET, 2026-12-01):
- rokovanje »PROGRAMBFNORMALU«, nato »F« (16 B), »M« (model, npr. »1802+…«), »SEND« + izbira šifrirnega
  simbola – enako kot CHIRP UV-17Pro;
- bloki 0x40 na naslovih 0x0000–0x8040, 0x9000, 0xA000–0xA2C0, 0xD000 – enako kot UV-17Pro;
- kanal 32 B: RX/TX BCD, tona, signalna skupina, PTT-ID, moč, zastavice (širina bit 6, skeniranje bit 2),
  ime 12 B na odmiku 20; modela »1802« ima 2 stopnji moči; pasovi 136–174, 200–260, 400–520 MHz.
"""
from chirp import chirp_common, directory
from chirp.drivers.baofeng_uv17Pro import UV17Pro


@directory.register
class BFH802(UV17Pro):
    VENDOR = "Baofeng"
    MODEL = "BF-H802"
    POWER_LEVELS = [chirp_common.PowerLevel("High", watts=5.00),
                    chirp_common.PowerLevel("Low", watts=1.00)]
    VALID_BANDS = [UV17Pro._vhf_range, UV17Pro._vhf2_range, UV17Pro._uhf_range]

    @classmethod
    def get_prompts(cls):
        rp = chirp_common.RadioPrompts()
        rp.experimental = ("Gonilnik je nov (narejen iz uradnega programa) in še ni preizkušen s to postajo. "
                           "Najprej samo preberi postajo in preveri kanale. Pred zapisom aplikacija vedno "
                           "shrani varnostno kopijo.")
        return rp
