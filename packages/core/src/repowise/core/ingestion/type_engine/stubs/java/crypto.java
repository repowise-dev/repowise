package javax.crypto;

import java.security.GeneralSecurityException;
import java.security.Key;

public interface SecretKey extends Key, javax.security.auth.Destroyable {}
public class Cipher { public static Cipher getInstance(String name); public final byte[] doFinal(); public final byte[] doFinal(byte[] of); public final byte[] getIV(); }
public class NoSuchPaddingException extends GeneralSecurityException {}
public class IllegalBlockSizeException extends GeneralSecurityException {}
public class BadPaddingException extends GeneralSecurityException {}
public class AEADBadTagException extends BadPaddingException {}
