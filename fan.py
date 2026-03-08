import logging
import async_timeout
from datetime import timedelta

from homeassistant.components.fan import FanEntity, FanEntityFeature
from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.event import async_track_time_interval

from .const import (
    CONF_USR_ID, CONF_DEVICE_ID, CONF_TOKEN, CONF_SSID,
    CONF_CONTROLLER_MODEL, CONF_DEVICE_TYPE,
    ERV_FAN_MAPPING, SUPPORTED_ERV_CONTROLLERS
)

_LOGGER = logging.getLogger(__name__)

URL_SET_ERV = "https://app.psmartcloud.com/App/ADevSetStatusSmallERV"
URL_GET_ERV = "https://app.psmartcloud.com/App/ADevGetStatusSmallERV"

POLLING_INTERVAL = timedelta(seconds=15)

async def async_setup_entry(hass, entry, async_add_entities):
    """Setup fan entity."""
    config = entry.data
    async_add_entities([PanasonicERVEntity(hass, config, entry.title)])

class PanasonicERVEntity(FanEntity):
    def __init__(self, hass, config, name):
        self._hass = hass
        self._usr_id = config[CONF_USR_ID]
        self._device_id = config[CONF_DEVICE_ID]
        self._token = config[CONF_TOKEN]
        self._ssid = config[CONF_SSID]
        self._attr_name = name
        self._attr_unique_id = f"panasonic_erv_{self._device_id}"

        self._profile = SUPPORTED_ERV_CONTROLLERS.get("SmallERV")
        self._fan_map = ERV_FAN_MAPPING

        self._is_on = False
        self._preset_mode = "low"
        self._last_params = {}
        
        self._unsub_polling = None

    @property
    def supported_features(self):
        return FanEntityFeature.SET_SPEED | FanEntityFeature.TURN_ON | FanEntityFeature.TURN_OFF

    @property
    def preset_modes(self):
        return list(self._fan_map.keys())

    @property
    def preset_mode(self):
        return self._preset_mode

    @property
    def should_poll(self):
        return False

    async def async_added_to_hass(self):
        await super().async_added_to_hass()
        self._unsub_polling = async_track_time_interval(
            self._hass, 
            self._async_update_interval_wrapper, 
            POLLING_INTERVAL
        )

    async def async_will_remove_from_hass(self):
        if self._unsub_polling:
            self._unsub_polling()
            self._unsub_polling = None
        await super().async_will_remove_from_hass()

    async def _async_update_interval_wrapper(self, now):
        await self.async_update()
        self.async_write_ha_state()

    async def async_update(self):
        await self._fetch_status(update_internal_state=True)

    async def _fetch_status(self, update_internal_state=True):
        headers = self._get_headers()
        payload = {
            "id": 0,
            "params": {
                "deviceId": self._device_id,
                "token": self._token,
                "usrId": self._usr_id
            }
        }
        
        try:
            session = async_get_clientsession(self._hass)
            async with async_timeout.timeout(5):
                response = await session.post(URL_GET_ERV, json=payload, headers=headers, ssl=False)
                json_data = await response.json()
                
                if json_data.get('errorCode') in ['3003', '3004']:
                    _LOGGER.error("SSID expired.")
                    return None

                if 'results' in json_data:
                    res = json_data['results']
                    self._last_params = res 
                    
                    if update_internal_state:
                        self._update_local_state(res)
                    
                    return res
        except Exception as e:
            _LOGGER.debug("Fetch ERV status failed: %s", e)
            return None
        return None

    def _update_local_state(self, res):
        run_sta = res.get('runSta', 0)
        self._is_on = (run_sta == 1)
        
        air_vo = res.get('airVo', 1)
        for mode, val in self._fan_map.items():
            if val == air_vo:
                self._preset_mode = mode
                break

    async def async_set_preset_mode(self, preset_mode):
        air_vo = self._fan_map.get(preset_mode, 1)
        await self._send_command({"airVo": air_vo})

    async def async_turn_on(self, **kwargs):
        await self._send_command({"runSta": 1})

    async def async_turn_off(self):
        await self._send_command({"runSta": 0})

    async def _send_command(self, changes):
        latest_params = await self._fetch_status(update_internal_state=False)
        
        if latest_params:
            current_params = latest_params.copy()
        else:
            _LOGGER.warning("Could not fetch latest ERV status, using cached params.")
            current_params = self._last_params.copy()

        current_params.update(changes)
        
        safe_keys = ["runSta", "airVo"]
        params = {k: v for k, v in current_params.items() if k in safe_keys}
        
        params["deviceId"] = self._device_id
        params["token"] = self._token
        params["usrId"] = self._usr_id

        headers = self._get_headers()
        try:
            session = async_get_clientsession(self._hass)
            async with async_timeout.timeout(10):
                await session.post(URL_SET_ERV, json={
                    "id": 0,
                    "params": params
                }, headers=headers, ssl=False)
                
                self._update_local_state(current_params)
                self._last_params = current_params
                
                self.async_write_ha_state()

        except Exception as e:
            _LOGGER.error("Set ERV failed: %s", e)

    def _get_headers(self):
        return {
            'Content-Type': 'application/json',
            'User-Agent': 'Mozilla/5.0 (iPhone; CPU iPhone OS 18_5 like Mac OS X)',
            'xtoken': f'SSID={self._ssid}',
            'DNT': '1', 'Origin': 'https://app.psmartcloud.com', 'X-Requested-With': 'XMLHttpRequest'
        }
