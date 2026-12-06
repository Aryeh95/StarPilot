"""The cellular radio switches off while parked when Galaxy's Networks page asks, and back on for drives (GPS)."""
import json
from unittest import mock

from openpilot.common.hardware.comma import modem as modem_module
from openpilot.common.hardware.comma.modem import RADIO_OFF_CHECK_S, Modem, State


class FakeModem:
  def __init__(self, params, *, radio_off_preferred=True, cfun=1):
    self.m = Modem()
    self.params, self.cfun, self.sent, self.now = params, cfun, [], 1000.0
    self.m._read_param = lambda key: params.get(key, "")
    self.m._publish_state = lambda **kw: self.m.S.update(kw)
    self.m._radio_off_preferred = lambda: radio_off_preferred
    self.m._at = self.at
    self.m._atv = self.atv

  def at(self, cmd):
    self.sent.append(cmd)
    if cmd.startswith("AT+CFUN="):
      self.cfun = int(cmd.split("=")[1].split(",")[0])
    return []

  def atv(self, cmd, pfx):
    self.sent.append(cmd)
    if cmd == "AT+CFUN?":
      return str(self.cfun)
    return "2,1" if cmd in ("AT+CREG?", "AT+CGREG?") else None


PARKED = {"IsOffroad": "1"}


def test_parked_searching_turns_the_radio_off_and_checks_once_a_minute():
  fake = FakeModem(PARKED)
  with mock.patch("os.path.exists", return_value=True), mock.patch("time.monotonic", side_effect=lambda: fake.now):
    assert fake.m._do_searching() == State.RADIO_OFF
    assert fake.m._do_radio_off() == State.RADIO_OFF
    assert fake.cfun == 4 and "AT+CFUN=4" in fake.sent
    assert fake.m.S["registration"] == "radio_off"
    fake.sent.clear()
    for _ in range(30):
      fake.now += 1
      assert fake.m._do_radio_off() == State.RADIO_OFF
    assert fake.sent == []  # no search, no SIM polling between checks
    fake.now += RADIO_OFF_CHECK_S
    fake.m._do_radio_off()
    assert fake.sent == ["AT+CFUN?", "AT+CFUN?"]  # still off: nothing re-sent


def test_a_modem_that_turned_itself_back_on_is_switched_off_again():
  fake = FakeModem(PARKED)
  with mock.patch("os.path.exists", return_value=True), mock.patch("time.monotonic", side_effect=lambda: fake.now):
    fake.m._do_radio_off()
    fake.cfun = 1
    fake.now += RADIO_OFF_CHECK_S
    fake.m._do_radio_off()
  assert fake.cfun == 4


def test_driving_turns_the_radio_back_on_for_gps():
  params = dict(PARKED)
  fake = FakeModem(params)
  with mock.patch("os.path.exists", return_value=True), mock.patch("time.monotonic", side_effect=lambda: fake.now):
    fake.m._do_radio_off()
    params["IsOffroad"] = "0"
    assert fake.m._do_radio_off() == State.SEARCHING
  assert fake.cfun == 1


def test_the_radio_stays_on_unless_parked_and_asked():
  for params, preferred in (({}, True), ({"IsOffroad": "0"}, True), (PARKED, False)):
    fake = FakeModem(params, radio_off_preferred=preferred)
    with mock.patch("os.path.exists", return_value=True):
      assert fake.m._do_searching() == State.CONNECTING
    assert "AT+CFUN=4" not in fake.sent


def test_a_connected_modem_hangs_up_before_the_radio_goes_off():
  params = {}
  fake = FakeModem(params)
  fake.m._ppp = mock.MagicMock(has_exited=lambda: False)
  fake.m._poll = lambda: None
  fake.m._roaming_allowed = False
  with mock.patch("os.path.exists", return_value=True):
    assert fake.m._do_connected() == State.CONNECTED
    params.update(PARKED)
    assert fake.m._do_connected() == State.DISCONNECTING


def test_sim_polling_skips_the_radio_off_state():
  fake = FakeModem(PARKED)
  fake.m.S["iccid"] = "89000000000000000000"
  fake.m._check_iccid(State.RADIO_OFF)
  assert fake.sent == []


def test_galaxy_choice_is_read_from_its_network_preferences(tmp_path):
  (tmp_path / "galaxy").mkdir()
  path = tmp_path / modem_module.NETWORK_PREFS
  with mock.patch("openpilot.starpilot.storage.starpilot_storage_root", return_value=tmp_path):
    assert Modem._radio_off_preferred() is False  # no file: on
    for value, expected in ((False, True), (True, False), ("false", False)):
      path.write_text(json.dumps({"prefer": "wifi", "cellularRadioParked": value}))
      assert Modem._radio_off_preferred() is expected
    path.write_text("{")
    assert Modem._radio_off_preferred() is False
    path.write_text(" " * 5000)
    assert Modem._radio_off_preferred() is False
