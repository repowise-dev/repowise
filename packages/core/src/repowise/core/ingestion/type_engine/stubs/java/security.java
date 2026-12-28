package java.security;

import java.io.Serializable;
import java.nio.ByteBuffer;

public class SecureClassLoader extends ClassLoader {}
public class GeneralSecurityException extends Exception {}
public class NoSuchAlgorithmException extends GeneralSecurityException {}
public class NoSuchProviderException extends GeneralSecurityException {}
public class KeyException extends GeneralSecurityException {}
public class InvalidKeyException extends KeyException {}
public class InvalidAlgorithmParameterException extends GeneralSecurityException {}
public class KeyStoreException extends GeneralSecurityException {}
public class UnrecoverableEntryException extends GeneralSecurityException {}
public class UnrecoverableKeyException extends UnrecoverableEntryException {}
public class SignatureException extends GeneralSecurityException {}
public interface Key extends Serializable { String getAlgorithm(); String getFormat(); byte[] getEncoded(); }
public interface Principal { String getName(); }
public abstract class MessageDigest extends MessageDigestSpi { public static MessageDigest getInstance(String name); public byte[] digest(); public byte[] digest(byte[] of); }
public abstract class MessageDigestSpi {}
public class SecureRandom extends java.util.Random {}
