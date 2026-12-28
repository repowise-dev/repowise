package android.location;

import android.os.Bundle;
import android.os.Parcelable;

public class Location implements Parcelable { public Location(String provider) {} public Location(Location other) {} public double getLatitude(); public double getLongitude(); public double getAltitude(); public float getAccuracy(); public float getVerticalAccuracyMeters(); public float getSpeed(); public float getBearing(); public long getTime(); public String getProvider(); public float distanceTo(Location other); public float bearingTo(Location other); public boolean hasAccuracy(); public boolean hasAltitude(); public boolean hasSpeed(); public boolean hasBearing(); public Bundle getExtras(); }
