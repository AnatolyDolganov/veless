from fastapi import APIRouter, Depends, HTTPException, Response

from ..security import current_user, custom_role_access
from ..services.current_weather import CurrentWeather, WeatherUnavailable, current_weather

router = APIRouter(tags=["weather"])


@router.get("/weather", dependencies=[Depends(current_user)])
@custom_role_access
def weather(response: Response) -> CurrentWeather:
    response.headers["Cache-Control"] = "private, no-store"
    try:
        return current_weather.get()
    except WeatherUnavailable as exc:
        raise HTTPException(502, "Погода на стройплощадке временно недоступна",
                            headers={"Cache-Control": "private, no-store"}) from exc
