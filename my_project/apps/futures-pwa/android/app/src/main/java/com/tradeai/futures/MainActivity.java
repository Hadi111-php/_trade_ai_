package com.tradeai.futures;

import android.os.Bundle;

import com.getcapacitor.BridgeActivity;

public class MainActivity extends BridgeActivity {
    @Override
    public void onCreate(Bundle savedInstanceState) {
        registerPlugin(PhoneFilesPlugin.class);
        super.onCreate(savedInstanceState);
    }
}
