import json
from typing import Optional

import flo_lib.http as http
from common_module.log.logger import logger


class ExotelService:
    def __init__(self, call_processing_base_url: str, exotel_app_id: str | None = None):
        self.call_processing_base_url = call_processing_base_url
        self.exotel_app_id = (exotel_app_id or '').strip() or None

        if not self.call_processing_base_url:
            raise ValueError(
                'call_processing_base_url is required in voice_agents config'
            )

    async def initiate_call(
        self,
        to_number: str,
        from_number: str,
        voice_agent_id: str,
        api_key: str,
        api_token: str,
        account_sid: str,
        subdomain: str,
        namespace_id: Optional[str] = None,
    ) -> dict:
        """
        Initiates an outbound call using Exotel v1 API

        Args:
            to_number: Destination phone number (E.164 format)
            from_number: Exotel virtual number (ExoPhone)
            voice_agent_id: ID of the voice agent
            api_key: Exotel API key
            api_token: Exotel API token
            account_sid: Exotel account SID
            subdomain: Exotel subdomain (e.g., api.exotel.com)
            namespace_id: Whose copy of the agent it is

        Returns:
            dict: Call details including call_sid and status
        """
        try:
            # status_callback_url = f'{self.call_processing_base_url}/webhooks/exotel/status'

            # Construct Exotel v1 API endpoint (append .json for JSON response)
            endpoint = (
                f'https://{subdomain}/v1/Accounts/{account_sid}/Calls/connect.json'
            )
            auth = http.BasicAuth(api_key, api_token)
            timeout = http.Timeout(15.0)

            app_id = self.exotel_app_id
            if not app_id:
                raise ValueError(
                    'exotel_app_id is not configured in [voice_agents] config.ini'
                )

            exotel_url = (
                f'http://my.exotel.com/{account_sid}/exoml/start_voice/{app_id}'
            )

            custom_field = {'voice_agent_id': voice_agent_id}
            if namespace_id:
                custom_field['namespace_id'] = namespace_id

            # Build form data payload for v1 API
            payload = {
                'From': to_number,  # customer number
                # 'To': to_number,
                'Url': exotel_url,  # exotel app which will handle the call flow
                'CallerId': from_number,  # exotel number
                'CallType': 'trans',
                # 'StatusCallback': status_callback_url,
                # 'StatusCallbackEvents[0]': 'terminal',
                # 'StatusCallbackEvents[1]': 'answered',
                'CustomField': json.dumps(custom_field),
            }

            masked_from = f'***{from_number[-4:]}'
            masked_to = f'***{to_number[-4:]}'
            logger.info(
                f'Initiating Exotel call from {masked_from} to {masked_to} for agent {voice_agent_id}'
            )

            # Make async API request
            async with http.AsyncClient(timeout=timeout, auth=auth) as client:
                response = await client.post(endpoint, data=payload)
                if response.status_code != 200:
                    error_text = response.text
                    raise ValueError(
                        f'Exotel API error: {response.status_code} - {error_text}'
                    )

                response_data = response.json()

                call_details = response_data.get('Call', {})
                call_sid = call_details.get('Sid')
                status = call_details.get('Status')

                logger.info(f'Exotel call created successfully. Call SID: {call_sid}')

                return {
                    'call_sid': call_sid,
                    'status': status,
                    'to_number': to_number,
                    'from_number': from_number,
                }

        except Exception as e:
            logger.error(f'Failed to initiate Exotel call: {str(e)}')
            raise ValueError(f'Failed to initiate call with Exotel: {str(e)}')
