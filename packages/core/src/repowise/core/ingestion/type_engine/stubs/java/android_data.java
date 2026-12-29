package android.database;

import android.os.Bundle;
import java.io.Closeable;

public interface Cursor extends Closeable { String getString(int at); int getInt(int at); long getLong(int at); short getShort(int at); float getFloat(int at); double getDouble(int at); byte[] getBlob(int at); int getType(int at); boolean isNull(int at); int getCount(); int getPosition(); int getColumnCount(); int getColumnIndex(String name); int getColumnIndexOrThrow(String name); String getColumnName(int at); String[] getColumnNames(); boolean moveToFirst(); boolean moveToNext(); boolean moveToLast(); boolean moveToPosition(int at); boolean isAfterLast(); boolean isClosed(); Bundle getExtras(); }
